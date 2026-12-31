"""The live stream (contract §13) over real HTTP, with real Postgres notifications."""

import contextlib
import itertools
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import text, update

from app.api.share import COOKIE
from app.config import get_settings
from app.db import get_engine, new_session
from app.models import ControlChange, Execution, Participant, RunControl, ShareLink
from app.schemas.run_control import StreamHint
from app.services import control, live
from app.share_gateway import create_share_app
from app.timeutil import utcnow
from tests import events as ev
from tests.conftest import serve
from tests.factories import make_controllable_execution
from tests.test_conformance import validate
from tests.test_control_e2e import wait_for

PATIENT = 30.0  # for requests whose speed is not what a test is about: the computer may be busy
SOON = 2.0  # far below PING_INTERVAL: only a notification can make a frame arrive this fast


@dataclass
class Frame:
    event: str
    data: Any
    at: float = field(default_factory=time.monotonic)


class Stream:
    """What a browser's EventSource sees, read on a thread of its own."""

    def __init__(self, url: str, cookie: str) -> None:
        self.frames: list[Frame] = []
        self.headers: dict[str, str] = {}
        self.retry: str | None = None
        self.ended = threading.Event()
        self._client = httpx2.Client(timeout=30)
        self._url, self._cookie = url, cookie
        self._closing = False
        threading.Thread(target=self._read, daemon=True).start()
        assert wait_for(lambda: bool(self.frames)), "the stream did not open"

    def _read(self) -> None:
        try:
            headers = {"Cookie": f"{COOKIE}={self._cookie}"}
            with self._client.stream("GET", f"{self._url}/share/stream", headers=headers) as response:
                self._socket = response.extensions["network_stream"].get_extra_info("socket")
                self.headers = dict(response.headers)
                event = ""
                for line in response.iter_lines():
                    if line.startswith("retry: "):
                        self.retry = line.removeprefix("retry: ")
                    elif line.startswith("event: "):
                        event = line.removeprefix("event: ")
                    elif line.startswith("data: "):
                        self.frames.append(Frame(event, json.loads(line.removeprefix("data: "))))
            self.ended.set()
        except (httpx2.HTTPError, httpx2.StreamError):
            assert self._closing, "the stream broke"

    @property
    def last(self) -> Frame:
        return self.frames[-1]

    @property
    def events(self) -> list[str]:
        return [frame.event for frame in self.frames]

    def close(self) -> None:
        self._closing = True
        # Closing alone is not enough: Linux keeps a socket open while another thread is reading from it.
        with contextlib.suppress(OSError):  # the stream may have ended already
            self._socket.shutdown(socket.SHUT_RDWR)
        self._client.close()


@dataclass
class Shared:
    """A run shared through a real gateway, next to the real main API."""

    api: str
    gateway: str
    execution_id: str
    app: FastAPI
    streams: list[Stream] = field(default_factory=list)
    seq: int = 0

    def join(self, role: str = "viewer") -> tuple[str, str]:
        """Returns (link id, cookie)."""
        created = httpx2.post(
            f"{self.api}/executions/{self.execution_id}/share-links", json={"role": role}, timeout=PATIENT
        ).json()
        joined = httpx2.post(
            f"{self.gateway}/share/join",
            json={"display_name": "Dana"},
            headers={"Authorization": f"Bearer {created['token']}"},
            timeout=PATIENT,
        )
        assert joined.status_code == 200, joined.text
        return created["link"]["id"], joined.cookies[COOKIE]

    def watch(self, cookie: str) -> Stream:
        self.streams.append(Stream(self.gateway, cookie))
        return self.streams[-1]

    def send(self, event: Callable[..., dict] = ev.log, **payload: Any) -> None:
        self.seq += 1
        response = httpx2.post(
            f"{self.api}/executions/{self.execution_id}/events",
            json={"events": [event(self.seq, self.seq, **payload)]},
            headers={"Authorization": f"Bearer {get_settings().ghostwatch_api_key}"},
            timeout=PATIENT,
        )
        assert response.status_code == 202, response.text


@pytest.fixture
def shared(live_api: str) -> Iterator[Shared]:
    with new_session() as session:
        execution_id = make_controllable_execution(session, last_event_at=utcnow()).id
        session.commit()
    app = create_share_app()
    with serve(app) as gateway:
        run = Shared(live_api, gateway, execution_id, app)
        yield run
        for stream in run.streams:
            stream.close()


def test_a_stream_from_hello_to_end(shared: Shared) -> None:
    _, cookie = shared.join("controller")
    stream = shared.watch(cookie)
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert stream.headers["cache-control"] == "no-cache, no-transform"
    assert stream.headers["x-accel-buffering"] == "no"
    assert stream.retry == "3000"
    assert stream.last.event == "hello"
    assert (stream.last.data["last_seq"], stream.last.data["control_state"]) == (0, "running")

    asked = time.monotonic()
    shared.send()
    assert wait_for(lambda: stream.last.data["last_seq"] == 1, SOON)
    pause = httpx2.post(
        f"{shared.gateway}/share/interventions",
        json={"action": "pause", "client_request_id": "a"},
        headers={"Cookie": f"{COOKIE}={cookie}"},
    )
    assert pause.status_code == 201, pause.text
    assert wait_for(lambda: stream.last.data["control_state"] == "pause_requested", SOON)
    assert stream.last.data["last_intervention_ordinal"] == 1
    shared.send(ev.execution_completed)
    assert stream.ended.wait(SOON)
    assert time.monotonic() - asked < live.PING_INTERVAL
    assert (stream.last.event, stream.last.data["execution_status"]) == ("end", "completed")
    assert set(stream.events[1:-1]) == {"changed"}
    for frame in stream.frames:  # every frame is a whole snapshot
        validate(StreamHint, frame.data)

    late = shared.watch(cookie)  # the run is over: say so at once
    assert late.ended.wait(SOON)
    assert late.events == ["hello", "end"]


def test_a_stream_needs_a_seat(shared: Shared) -> None:
    for cookie in ({}, {"Cookie": f"{COOKIE}=guess"}):
        response = httpx2.get(f"{shared.gateway}/share/stream", headers=cookie, timeout=SOON)
        assert (response.status_code, response.json()["error"]["code"]) == (401, "unauthorized")


def test_revoking_a_link_ends_its_streams_and_no_others(shared: Shared) -> None:
    revoked_link, cookie = shared.join()
    _, other_cookie = shared.join()
    stream, other = shared.watch(cookie), shared.watch(other_cookie)
    httpx2.delete(f"{shared.api}/executions/{shared.execution_id}/share-links/{revoked_link}")
    assert stream.ended.wait(SOON)
    assert (stream.last.event, stream.last.data) == ("revoked", {})
    shared.send()
    assert wait_for(lambda: other.last.event == "changed", SOON)
    assert "revoked" not in other.events


def test_an_expired_link_ends_its_stream(shared: Shared, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing announces an expiry, so the regular look has to notice it."""
    monkeypatch.setattr(live, "PING_INTERVAL", 0.4)
    link, cookie = shared.join()
    stream = shared.watch(cookie)
    with new_session() as session:
        session.execute(
            update(ShareLink).where(ShareLink.id == link).values(expires_at=utcnow() + timedelta(seconds=0.5))
        )
        session.commit()
    assert stream.ended.wait(SOON)
    assert stream.last.event == "revoked"


def test_a_quiet_stream_is_kept_open_with_pings(shared: Shared, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "PING_INTERVAL", 0.4)
    stream = shared.watch(shared.join()[1])
    assert wait_for(lambda: stream.events.count("ping") >= 2, SOON)
    assert set(stream.events) == {"hello", "ping"}
    # A real event with the whole snapshot: EventSource never shows a page an SSE comment.
    assert all(frame.data == stream.frames[0].data for frame in stream.frames)


def test_a_viewer_hears_at_once_who_took_control_and_what_was_delivered(shared: Shared) -> None:
    """Neither comes with an event of the agent, so nothing else would wake the stream."""
    stream = shared.watch(shared.join()[1])
    _, cookie = shared.join("controller")
    assert wait_for(lambda: stream.last.data["control_revision"] == 1, SOON)
    httpx2.post(
        f"{shared.gateway}/share/interventions",
        json={"action": "pause", "client_request_id": "a"},
        headers={"Cookie": f"{COOKIE}={cookie}"},
    )
    assert wait_for(lambda: stream.last.data["control_revision"] == 2, SOON)

    def poll() -> None:
        response = httpx2.get(
            f"{shared.api}/executions/{shared.execution_id}/commands",
            headers={"Authorization": f"Bearer {get_settings().ghostwatch_api_key}"},
        )
        assert response.status_code == 200, response.text

    poll()
    assert wait_for(lambda: stream.last.data["control_revision"] == 3, SOON)
    frames = len(stream.frames)
    for _ in range(3):
        poll()  # as every second: nothing new, so nobody is woken
    time.sleep(live.MIN_INTERVAL * 3)
    assert len(stream.frames) == frames


def test_a_viewer_hears_at_once_when_control_changes_hands(shared: Shared) -> None:
    stream = shared.watch(shared.join()[1])
    dana, sam = (shared.join("controller")[1] for _ in range(2))
    revisions = itertools.count(1)

    def heard() -> bool:
        revision = next(revisions)
        return wait_for(lambda: stream.last.data["control_revision"] == revision, SOON)

    assert heard()  # Dana has joined
    for who, path in ((sam, "request"), (dana, "release"), (sam, "request")):
        httpx2.post(f"{shared.gateway}/share/control/{path}", headers={"Cookie": f"{COOKIE}={who}"})
        assert heard(), path

    # Sam's browser goes to another run, so nobody has control of this one any more.
    with new_session() as session:
        other = make_controllable_execution(session, last_event_at=utcnow()).id
        session.commit()
    link = httpx2.post(f"{shared.api}/executions/{other}/share-links", json={"role": "viewer"}).json()
    httpx2.post(
        f"{shared.gateway}/share/join",
        json={"display_name": "Sam"},
        headers={"Authorization": f"Bearer {link['token']}", "Cookie": f"{COOKIE}={sam}"},
    )
    assert heard()
    control = httpx2.get(f"{shared.api}/executions/{shared.execution_id}/control").json()
    assert control["controller"] is None


def test_a_burst_of_changes_becomes_few_frames(shared: Shared) -> None:
    stream = shared.watch(shared.join()[1])
    started = time.monotonic()
    for _ in range(60):
        shared.send()
    took = time.monotonic() - started
    assert wait_for(lambda: stream.last.data["last_seq"] == 60, SOON)  # and the last one is never lost
    assert len(stream.frames) <= took / live.MIN_INTERVAL + 3
    gaps = [later.at - earlier.at for earlier, later in zip(stream.frames, stream.frames[1:], strict=False)]
    assert min(gaps) > live.MIN_INTERVAL * 0.6


def test_a_missed_notification_only_makes_an_update_late(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "PING_INTERVAL", 0.5)
    monkeypatch.setattr(live, "CHANNEL", "nobody_listens_here")  # the feed already listens on the real one
    stream = shared.watch(shared.join()[1])
    shared.send()
    assert wait_for(lambda: stream.last.event == "changed", SOON)


def test_the_feed_recovers_when_postgres_drops_its_connection(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "RECONNECT_DELAY", 0.7)
    stream = shared.watch(shared.join()[1])
    listening = text("SELECT pid FROM pg_stat_activity WHERE query = :q AND datname = current_database()")

    def listeners() -> list[int]:
        with get_engine().connect() as connection:
            return list(connection.scalars(listening, {"q": f"LISTEN {live.CHANNEL}"}))

    (before,) = listeners()
    with get_engine().connect() as connection:
        connection.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": before})
        connection.commit()
    assert wait_for(lambda: not listeners(), 0.5)
    shared.send()
    assert not listeners(), "the feed was back too soon for this test to show anything"
    assert wait_for(lambda: stream.last.data["last_seq"] == 1, SOON)  # announced while nobody listened
    shared.send()
    assert wait_for(lambda: stream.last.data["last_seq"] == 2, SOON)


def test_open_streams_do_not_use_up_the_database_connections(shared: Shared) -> None:
    """The pool has 15 at most. A stream that kept one would lock everybody else out."""
    _, cookie = shared.join()
    _, other = shared.join()
    streams = [shared.watch(who) for who in (cookie, other) for _ in range(10)]
    headers = {"Cookie": f"{COOKIE}={cookie}"}
    response = httpx2.get(f"{shared.gateway}/share/trace", headers=headers, timeout=SOON)
    assert response.status_code == 200
    shared.send()
    assert wait_for(lambda: all(stream.last.event == "changed" for stream in streams), SOON)


@pytest.mark.parametrize("path", ["join", "interventions"])
def test_slow_uploads_do_not_use_up_the_database_connections(shared: Shared, path: str) -> None:
    """Whoever has a link can start to send a body and then stop. That must not lock everybody else out."""
    with httpx2.Client() as owner:
        link = f"{shared.api}/executions/{shared.execution_id}/share-links"
        token = owner.post(link, json={"role": "viewer"}).json()["token"]
    _, cookie = shared.join()
    address = httpx2.URL(shared.gateway)
    head = (
        f"POST /api/v1/share/{path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n"
        f"Cookie: {COOKIE}={cookie}\r\nContent-Type: application/json\r\nContent-Length: 50\r\n\r\n{{"
    )
    uploads = [socket.create_connection((address.host, address.port)) for _ in range(20)]
    try:
        for upload in uploads:
            upload.sendall(head.encode())
        time.sleep(0.5)  # until the gateway has checked who they are and waits for the rest
        headers = {"Cookie": f"{COOKIE}={cookie}"}
        response = httpx2.get(f"{shared.gateway}/share/trace", headers=headers, timeout=SOON)
        assert response.status_code == 200
    finally:
        for upload in uploads:
            upload.close()


def test_a_stream_is_let_go_when_its_reader_leaves(shared: Shared) -> None:
    """A tab that is closed must not keep running queries here for as long as the run lasts."""
    waiting = shared.app.state.changes._waiting
    stream = shared.watch(shared.join()[1])
    assert wait_for(lambda: len(waiting[shared.execution_id]) == 1, SOON)
    stream.close()
    assert wait_for(lambda: shared.execution_id not in waiting, SOON)


# Two requests at the same moment


def at_once(count: int, call: Callable[[int], httpx2.Response]) -> list[int]:
    ready = threading.Barrier(count)

    def run(index: int) -> int:
        ready.wait(5)
        return call(index).status_code

    with ThreadPoolExecutor(count) as pool:
        return sorted(pool.map(run, range(count)))


def test_only_one_of_many_simultaneous_requests_wins(shared: Shared) -> None:
    created = httpx2.post(
        f"{shared.api}/executions/{shared.execution_id}/share-links", json={"role": "controller"}
    ).json()
    cookies: dict[str, str] = {}  # participant id -> cookie

    def join(index: int) -> httpx2.Response:
        response = httpx2.post(
            f"{shared.gateway}/share/join",
            json={"display_name": f"Person {index}"},
            headers={"Authorization": f"Bearer {created['token']}"},
            timeout=10,
        )
        cookies[response.json()["participant"]["id"]] = response.cookies[COOKIE]
        return response

    def post(person: str, path: str, body: dict | None = None) -> httpx2.Response:
        headers = {"Cookie": f"{COOKIE}={cookies[person]}"}
        return httpx2.post(f"{shared.gateway}/share/{path}", json=body, headers=headers, timeout=10)

    def control() -> tuple[str | None, set[str]]:
        """Who has control, and who is waiting for it."""
        answer = httpx2.get(f"{shared.api}/executions/{shared.execution_id}/control").json()
        waiting = {request["participant"]["id"] for request in answer["control_requests"]}
        return answer["controller"] and answer["controller"]["id"], waiting

    assert at_once(6, join) == [200] * 6  # all of them while nobody has control
    first, waiting = control()
    people = list(cookies)
    assert first in people and waiting == set()

    def pause(index: int) -> httpx2.Response:
        return post(first, "interventions", {"action": "pause", "client_request_id": f"r-{index}"})

    assert at_once(6, pause) == [201, 409, 409, 409, 409, 409]
    post(first, "interventions", {"action": "resume", "client_request_id": "resume"})
    # The agent has not confirmed the resume yet, but it can be paused again: once, however often that is sent.
    assert at_once(3, lambda _: pause(99)) == [200, 200, 201]
    assert at_once(3, lambda index: pause(100 + index)) == [409] * 3

    # The controller gives control to everybody at once: only the first of these still had it to give.
    others = [person for person in people if person != first]
    give = lambda index: post(first, "control/hand-off", {"participant_id": others[index]})  # noqa: E731
    assert at_once(5, give) == [200, 409, 409, 409, 409]
    second, waiting = control()
    assert second in others and waiting == set()

    # They give it up while everybody else asks for it, some before and some after.
    others = [person for person in people if person != second]

    def give_up_or_ask(index: int) -> httpx2.Response:
        return post(second, "control/release") if index == 5 else post(others[index], "control/request")

    assert at_once(6, give_up_or_ask) == [200] * 6
    third, waiting = control()
    assert waiting <= set(others) - {third}

    with new_session() as session:
        changes = session.query(ControlChange).order_by(ControlChange.ordinal).all()
        assert [change.ordinal for change in changes] == list(range(1, len(changes) + 1))
        expected = ["joined", "handed_off", "released", *(["taken"] if third else [])]
        assert [change.reason for change in changes] == expected
        assert session.query(Participant).count() == 6
        assert session.get(Execution, shared.execution_id).status == "running"


def test_one_of_many_who_take_control_from_somebody_who_is_away_gets_it(shared: Shared) -> None:
    cookies = [shared.join("controller")[1] for _ in range(6)]
    with new_session() as session:
        session.query(Participant).update({"last_seen_at": utcnow() - timedelta(minutes=1)})
        session.commit()

    def take(index: int) -> httpx2.Response:
        headers = {"Cookie": f"{COOKIE}={cookies[index + 1]}"}
        return httpx2.post(f"{shared.gateway}/share/control/request", headers=headers, timeout=10)

    assert at_once(5, take) == [200] * 5
    control = httpx2.get(f"{shared.api}/executions/{shared.execution_id}/control").json()
    assert len(control["control_requests"]) == 4
    with new_session() as session:
        joined, taken = session.query(ControlChange).order_by(ControlChange.ordinal)
        assert (joined.reason, taken.reason, taken.previous_controller_id) == (
            "joined", "taken", joined.controller_id,
        )  # fmt: skip
        assert taken.controller_id == control["controller"]["id"]


def test_whoever_waits_to_join_gets_control_when_they_have_joined(shared: Shared) -> None:
    """Not when they started to wait: until then somebody else may have used the control they had."""
    created = httpx2.post(
        f"{shared.api}/executions/{shared.execution_id}/share-links", json={"role": "controller"}
    ).json()

    def join() -> httpx2.Response:
        headers = {"Authorization": f"Bearer {created['token']}"}
        return httpx2.post(
            f"{shared.gateway}/share/join", json={"display_name": "Kim"}, headers=headers, timeout=PATIENT
        )

    waiting = text("SELECT count(*) FROM pg_locks WHERE NOT granted")
    with ThreadPoolExecutor(1) as pool, new_session() as somebody, new_session() as looking:
        somebody.get(Execution, shared.execution_id, with_for_update=True)
        joining = pool.submit(join)
        wait_for(lambda: looking.scalar(waiting) > 0)
        released_at = utcnow()
        somebody.rollback()
        assert joining.result().status_code == 200
    with new_session() as session:
        (change,) = session.query(ControlChange)
        assert change.reason == "joined" and change.changed_at >= released_at


def test_somebody_who_asks_again_at_once_is_waiting(shared: Shared) -> None:
    """Whoever answers a hand-off still has the person in memory as they were: no longer waiting."""
    shared.join("controller")
    shared.join("controller")
    with new_session() as answering, new_session() as asking:
        _, person = answering.query(Participant).order_by(Participant.joined_at)
        assert person.control_requested_at is None
        asking.get(Participant, person.id).control_requested_at = utcnow()
        asking.commit()
        (request,) = control.get_control(answering, shared.execution_id).control_requests
        assert request.participant.id == person.id


def test_a_sign_of_life_is_kept_whatever_becomes_of_the_request(shared: Shared) -> None:
    """Seen from other connections: it is stored although the request is refused, and it waits for nobody."""
    _, cookie = shared.join("viewer")

    def people() -> list[str]:
        answer = httpx2.get(f"{shared.api}/executions/{shared.execution_id}/presence")
        return [person["display_name"] for person in answer.json()["people"]]

    def go_quiet() -> None:
        with new_session() as session:
            session.query(Participant).update({"last_seen_at": utcnow() - timedelta(minutes=1)})
            session.commit()
        assert people() == []

    def post(path: str, body: dict | None = None) -> int:
        headers = {"Cookie": f"{COOKIE}={cookie}"}
        return httpx2.post(
            f"{shared.gateway}/share/{path}", json=body, headers=headers, timeout=SOON
        ).status_code

    go_quiet()
    assert post("interventions", {"action": "pause", "client_request_id": "a"}) == 403
    assert people() == ["Dana"]
    go_quiet()
    with new_session() as ingestion:  # holds what it locks while it stores a large batch
        ingestion.get(Execution, shared.execution_id, with_for_update=True)
        ingestion.get(RunControl, shared.execution_id, with_for_update=True)
        assert post("heartbeat") == 200
        assert people() == ["Dana"]


@pytest.mark.parametrize(("forwarded", "secure"), [("https", True), ("http", False), (None, False)])
def test_the_cookie_is_secure_when_the_forwarder_says_https(
    shared: Shared, forwarded: str | None, secure: bool
) -> None:
    """A tunnel ends TLS, so the gateway itself only ever sees plain HTTP."""
    created = httpx2.post(
        f"{shared.api}/executions/{shared.execution_id}/share-links", json={"role": "viewer"}
    ).json()
    headers = {"Authorization": f"Bearer {created['token']}"}
    if forwarded:
        headers["X-Forwarded-Proto"] = forwarded
    response = httpx2.post(f"{shared.gateway}/share/join", json={"display_name": "Dana"}, headers=headers)
    assert ("; secure" in response.headers["set-cookie"].lower()) is secure
