"""Share links and the share gateway (contract §13, §14), above all what they must refuse."""

import itertools
import json
import re
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_session_factory
from app.api.share import COOKIE, MAX_BODY_BYTES, router
from app.config import get_settings
from app.db import get_session
from app.models import Execution, Participant, RunControl, ShareLink
from app.schemas.common import ErrorEnvelope, Page
from app.schemas.events import StoredEvent
from app.schemas.run_control import (
    ControlChange,
    Intervention,
    Presence,
    ShareLinkCreated,
    ShareSession,
    StreamHint,
)
from app.schemas.run_control import RunControl as RunControlSchema
from app.schemas.run_control import ShareLink as ShareLinkSchema
from app.schemas.traces import Trace
from app.share_gateway import create_share_app
from app.timeutil import utcnow
from tests import events as ev
from tests.events import new_step_id, post_events
from tests.factories import make_agent, make_controllable_execution, make_execution
from tests.test_conformance import validate

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")

# Every route of the gateway, and what it asks for. A new route fails the sweep until it is listed.
LINK_TOKEN, SEAT = "link token", "participant cookie"
GATEWAY_ROUTES = {
    ("POST", "/share/join"): LINK_TOKEN,
    ("GET", "/share/session"): SEAT,
    ("GET", "/share/trace"): SEAT,
    ("GET", "/share/events"): SEAT,
    ("GET", "/share/control"): SEAT,
    ("GET", "/share/control/changes"): SEAT,
    ("POST", "/share/control/request"): SEAT,
    ("POST", "/share/control/hand-off"): SEAT,
    ("POST", "/share/control/release"): SEAT,
    ("POST", "/share/heartbeat"): SEAT,
    ("GET", "/share/interventions"): SEAT,
    ("POST", "/share/interventions"): SEAT,
    ("GET", "/share/hint"): SEAT,
    ("GET", "/share/stream"): SEAT,
}
SEAT_ROUTES = [route for route, needs in GATEWAY_ROUTES.items() if needs == SEAT]


@pytest.fixture
def gateway(db_session: Session) -> FastAPI:
    app = create_share_app()
    app.dependency_overrides[get_session] = lambda: db_session

    class Shared:
        def __enter__(self) -> Session:
            return db_session

        def __exit__(self, *_: object) -> None: ...

    app.dependency_overrides[get_session_factory] = lambda: Shared
    return app


@pytest.fixture
def execution(db_session: Session) -> Execution:
    return make_controllable_execution(db_session)


def browser(gateway: FastAPI, *, https: bool = False) -> TestClient:
    """A separate browser: it has its own cookies."""
    scheme = "https" if https else "http"
    return TestClient(gateway, base_url=f"{scheme}://share.test/api/v1", raise_server_exceptions=False)


def mint(client: TestClient, execution: Execution, role: str = "viewer", **body: Any) -> ShareLinkCreated:
    url = f"/api/v1/executions/{execution.id}/share-links"
    response = client.post(url, json={"role": role, **body})
    assert response.status_code == 201, response.text
    return validate(ShareLinkCreated, response.content)


def join(client: TestClient, token: str, name: str = "Dana") -> Response:
    return client.post(
        "/share/join", json={"display_name": name}, headers={"Authorization": f"Bearer {token}"}
    )


def quiet_for(session: Session, name: str, seconds: float) -> None:
    """As if this person's last sign of life had been that long ago."""
    person = session.scalars(select(Participant).where(Participant.display_name == name)).one()
    person.last_seen_at = utcnow() - timedelta(seconds=seconds)
    session.flush()


def presence_of(client: TestClient, execution: Execution) -> Presence:
    """What the dashboard is told."""
    response = client.get(f"/api/v1/executions/{execution.id}/presence")
    assert response.status_code == 200, response.text
    return validate(Presence, response.content)


def names(presence: Presence) -> list[str]:
    return [person.display_name for person in presence.people]


def assert_error(response: Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert validate(ErrorEnvelope, response.content).error.code == code


# Making and revoking links


def test_a_link_and_its_token(
    db_client: TestClient, db_session: Session, execution: Execution, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = mint(db_client, execution, "controller", label="On-call")
    assert re.fullmatch(r"gws_[A-Za-z0-9_-]{43}", created.token)
    assert (created.join_path, created.join_url) == (f"/live#t={created.token}", None)
    link = created.link
    assert (link.role, link.label, link.revoked_at, link.claimed_by, link.participant_count) == (
        "controller", "On-call", None, None, 0,
    )  # fmt: skip
    assert link.expires_at - link.created_at == timedelta(hours=24)

    stored = db_session.get(ShareLink, link.id)
    assert created.token not in str(vars(stored))  # only a hash is kept
    listed = db_client.get(f"/api/v1/executions/{execution.id}/share-links")
    assert created.token not in listed.text
    assert validate(Page[ShareLinkSchema], listed.content).items == [link]

    monkeypatch.setattr(get_settings(), "share_public_origin", "https://demo.example/")
    created = mint(db_client, execution)
    assert created.join_url == f"https://demo.example/live#t={created.token}"


def test_who_can_be_given_a_link(db_client: TestClient, db_session: Session, execution: Execution) -> None:
    ordinary = make_execution(db_session, make_agent(db_session))
    ended = make_controllable_execution(db_session, status="completed")

    def attempt(run: Execution, role: str = "controller") -> Response:
        return db_client.post(f"/api/v1/executions/{run.id}/share-links", json={"role": role})

    assert_error(attempt(ordinary), 409, "run_not_controllable")
    assert_error(attempt(ended), 409, "execution_already_terminal")
    for run in (ordinary, ended, execution):
        assert attempt(run, "viewer").status_code == 201  # watching is always possible
    assert [attempt(execution).status_code for _ in range(2)] == [201, 201]
    assert_error(
        db_client.post("/api/v1/executions/exe_0/share-links", json={"role": "viewer"}), 404, "not_found"
    )
    for body in ({}, {"role": "owner"}, {"role": "viewer", "expires_in_ms": 0},
                 {"role": "viewer", "expires_in_ms": 7 * 24 * 3_600_000 + 1}):  # fmt: skip
        response = db_client.post(f"/api/v1/executions/{execution.id}/share-links", json=body)
        assert_error(response, 422, "validation_error")


def test_revoking_a_link_again_or_through_another_run_changes_nothing(
    db_client: TestClient, db_session: Session, execution: Execution
) -> None:
    url = f"/api/v1/executions/{execution.id}/share-links"
    first = mint(db_client, execution, "controller").link
    revoked = validate(ShareLinkSchema, db_client.delete(f"{url}/{first.id}").content)
    assert revoked.revoked_at is not None
    assert (
        db_client.delete(f"{url}/{first.id}").json()["revoked_at"]
        == db_client.get(url).json()["items"][0]["revoked_at"]
    )  # revoking again changes nothing

    second = mint(db_client, execution, "controller").link
    other = make_controllable_execution(db_session)
    wrong_run = db_client.delete(f"/api/v1/executions/{other.id}/share-links/{second.id}")
    assert_error(wrong_run, 404, "not_found")
    assert db_session.get(ShareLink, second.id).revoked_at is None


# Joining


@pytest.mark.parametrize("https", [False, True])
def test_joining_sets_a_cookie_that_scripts_and_other_sites_cannot_use(
    db_client: TestClient, db_session: Session, gateway: FastAPI, execution: Execution, https: bool
) -> None:
    created = mint(db_client, execution, "controller")
    dana = browser(gateway, https=https)
    response = join(dana, created.token, "  Dana  ")
    assert response.status_code == 200, response.text
    session = validate(ShareSession, response.content)
    assert (session.participant.display_name, session.participant.role) == ("Dana", "controller")
    assert session.participant.name_verified is False
    assert (session.execution_id, session.agent_name) == (execution.id, "Test Agent")
    assert session.link_expires_at == created.link.expires_at

    value, *attributes = [part.strip() for part in response.headers["set-cookie"].split(";")]
    attributes = {attribute.lower() for attribute in attributes}
    assert {"httponly", "samesite=strict", "path=/api/v1/share"} <= attributes
    assert ("secure" in attributes) is https
    (max_age,) = (int(a.partition("=")[2]) for a in attributes if a.startswith("max-age="))
    assert 86_390 <= max_age <= 86_400  # as long as the link
    secret = value.removeprefix(f"{COOKIE}=")
    assert secret not in response.text
    assert secret not in str(vars(db_session.scalars(select(Participant)).one()))

    assert validate(ShareSession, dana.get("/share/session").content) == session


def test_any_number_of_people_can_join_through_a_link(
    db_client: TestClient, gateway: FastAPI, execution: Execution
) -> None:
    for role, first_joiner in (("controller", "Dana"), ("viewer", None)):
        link = mint(db_client, execution, role)
        dana, sam, kim = browser(gateway), browser(gateway), browser(gateway)
        first = join(dana, link.token).json()
        assert join(dana, link.token, "Somebody else").json() == first  # the same browser comes back
        people = {join(who, link.token, "Sam").json()["participant"]["id"] for who in (sam, kim, sam)}
        assert len(people | {first["participant"]["id"]}) == 3

        listed = db_client.get(f"/api/v1/executions/{execution.id}/share-links").json()["items"]
        (shown,) = [item for item in listed if item["id"] == link.link.id]
        assert shown["participant_count"] == 3
        assert (shown["claimed_by"] or {}).get("display_name") == first_joiner


def test_one_browser_has_one_seat_at_a_time(
    db_client: TestClient, gateway: FastAPI, execution: Execution
) -> None:
    """A known limit: there is one cookie, so joining a second link leaves the first one."""
    dana = browser(gateway)
    join(dana, mint(db_client, execution, "controller").token)
    join(dana, mint(db_client, execution).token)
    assert dana.get("/share/session").json()["participant"]["role"] == "viewer"


@pytest.mark.parametrize("name", ["", "   ", "x" * 41, "a\x00b", None, 7])
def test_names_are_checked(
    db_client: TestClient, gateway: FastAPI, execution: Execution, name: object
) -> None:
    response = join(browser(gateway), mint(db_client, execution).token, name)
    assert_error(response, 422, "validation_error")
    assert response.json()["error"]["details"][0]["loc"] == ["body", "display_name"]


BREAKS_UP_TEXT = [
    "\n", "\t", "\x1b", "\x7f", "\x85", "\u2028", "\u2029", "\u202a", "\u202e", "\u202c", "\u2066", "\u2069",
]  # fmt: skip


@pytest.mark.parametrize("char", BREAKS_UP_TEXT)
def test_a_name_cannot_break_up_or_turn_around_the_text_it_is_shown_in(
    db_client: TestClient, gateway: FastAPI, execution: Execution, char: str
) -> None:
    response = join(browser(gateway), mint(db_client, execution).token, f"Sam{char}Lee")
    assert_error(response, 422, "validation_error")
    (detail,) = response.json()["error"]["details"]
    assert (detail["loc"], detail["msg"]) == (
        ["body", "display_name"],
        "A name can't contain line breaks, control characters or characters that change the text direction.",
    )


@pytest.mark.parametrize("char", [*BREAKS_UP_TEXT, "\ud800"])
def test_a_link_label_is_checked_like_a_name(db_client: TestClient, execution: Execution, char: str) -> None:
    links = f"/api/v1/executions/{execution.id}/share-links"
    body = json.dumps({"role": "viewer", "label": f"On{char}call"})
    response = db_client.post(links, content=body, headers={"Content-Type": "application/json"})
    assert_error(response, 422, "validation_error")
    (detail,) = response.json()["error"]["details"]
    assert (detail["loc"], detail["msg"]) == (
        ["body", "label"],
        "A label can't contain line breaks, control characters or characters that change the text direction.",
    )
    assert db_client.get(links).json()["items"] == []


@pytest.mark.parametrize(
    "name",
    ["Zoë O'Neil", "山田 太郎", "דנה", "محمد\u200f", "می\u200cنا", "\U0001f469\u200d\U0001f4bb Dana"],
    ids=["accent", "japanese", "hebrew", "arabic with a direction mark", "persian with a non-joiner", "joined emoji"],
)  # fmt: skip
def test_names_from_any_language_are_fine(
    db_client: TestClient, gateway: FastAPI, execution: Execution, name: str
) -> None:
    response = join(browser(gateway), mint(db_client, execution).token, name)
    assert response.status_code == 200, response.text
    assert response.json()["participant"]["display_name"] == name
    assert mint(db_client, execution, label=name).link.label == name


# What a participant sees and does


def test_a_participant_sees_the_same_run_as_the_dashboard(
    db_client: TestClient, db_session: Session, gateway: FastAPI, auth: dict, execution: Execution
) -> None:
    dana = browser(gateway)
    join(dana, mint(db_client, execution, "controller").token)
    asked = dana.post(
        "/share/interventions", json={"action": "instruct", "text": "Be brief.", "client_request_id": "a"}
    )
    assert asked.status_code == 201, asked.text
    intervention = validate(Intervention, asked.content)
    step = new_step_id()
    post_events(db_client, auth, execution.id, [
        ev.step_started(1, step, 10), ev.step_completed(2, step, 20),
        ev.control(3, "instruction_received", 30, intervention_id=intervention.id),
    ])  # fmt: skip

    main = f"/api/v1/executions/{execution.id}"
    for name, schema in {
        "trace": Trace, "events": Page[StoredEvent], "control": RunControlSchema,
        "interventions": Page[Intervention],
    }.items():  # fmt: skip
        shared = dana.get(f"/share/{name}")
        assert shared.status_code == 200, shared.text
        validate(schema, shared.content)
        assert shared.json() == db_client.get(f"{main}/{name}").json()

    newer = dana.get("/share/events?after_seq=2").json()
    assert ([event["seq"] for event in newer["items"]], newer["total"]) == ([3], 1)
    hint = validate(StreamHint, dana.get("/share/hint").content)
    assert (hint.execution_id, hint.execution_status, hint.control_state) == (
        execution.id,
        "running",
        "running",
    )
    assert (hint.last_seq, hint.last_intervention_ordinal) == (3, 1)
    assert hint.control_revision == 3  # Dana took the seat, asked, and the agent confirmed


def test_the_hint_of_an_ordinary_run_that_has_done_nothing_yet(
    db_client: TestClient, db_session: Session, gateway: FastAPI
) -> None:
    ordinary = make_execution(db_session, make_agent(db_session))
    sam = browser(gateway)
    join(sam, mint(db_client, ordinary).token)
    assert sam.get("/share/hint").json() == {
        "execution_id": ordinary.id,
        "execution_status": "running",
        "last_seq": 0,
        "last_intervention_ordinal": 0,
        "control_revision": 0,
        "control_state": None,
    }


def test_the_revision_moves_exactly_when_the_control_bar_or_the_audit_list_changes(
    db_client: TestClient, db_session: Session, gateway: FastAPI, auth: dict, execution: Execution
) -> None:
    """A page that refetches both whenever `control_revision` goes up is never behind, and never busy."""
    sam, dana, kim, lee = (browser(gateway) for _ in range(4))
    links: dict[str, ShareLinkCreated] = {"sam": mint(db_client, execution)}
    join(sam, links["sam"].token, "Sam")
    ids: dict[str, str] = {}
    people: dict[str, str] = {}
    seq = itertools.count(1)

    def ask(name: str, action: str, text: str | None = None) -> None:
        response = dana.post(
            "/share/interventions", json={"action": action, "text": text, "client_request_id": name}
        )
        assert response.status_code == 201, response.text
        ids[name] = response.json()["id"]

    def poll() -> None:
        assert db_client.get(f"/api/v1/executions/{execution.id}/commands", headers=auth).status_code == 200

    def send(event: dict) -> None:
        response = post_events(db_client, auth, execution.id, [event])
        assert response.status_code == 202, response.text

    def control(name: str, **payload: Any) -> None:
        send(ev.control(next(seq), name, 1000, **payload))

    def link(name: str) -> None:
        links[name] = mint(db_client, execution, "controller")

    def come(client: TestClient, link_name: str, name: str) -> None:
        response = join(client, links[link_name].token, name)
        assert response.status_code == 200, response.text
        people[name] = response.json()["participant"]["id"]

    def post(client: TestClient, path: str, body: dict | None = None) -> None:
        assert client.post(f"/share/control/{path}", json=body).status_code == 200, path

    def expire(name: str) -> None:
        db_session.get(ShareLink, links[name].link.id).expires_at = utcnow()
        db_session.flush()

    def revoke(name: str) -> None:
        db_client.delete(f"/api/v1/executions/{execution.id}/share-links/{links[name].link.id}")

    steps = [
        ("another viewer joins", False, lambda: join(browser(gateway), links["sam"].token, "Ada")),
        ("a controller link is made", False, lambda: link("dana")),
        ("somebody joins with it", True, lambda: come(dana, "dana", "Dana")),
        ("the controller joins again", False, lambda: come(dana, "dana", "Dana")),
        ("the controller asks for control", False, lambda: post(dana, "request")),
        ("somebody else joins with it", False, lambda: come(kim, "dana", "Kim")),
        ("they ask for control", True, lambda: post(kim, "request")),
        ("they ask again", False, lambda: post(kim, "request")),
        ("they get it", True, lambda: post(dana, "hand-off", {"participant_id": people["Kim"]})),
        ("they give it to themselves", False, lambda: post(
            kim, "hand-off", {"participant_id": people["Kim"]})),
        ("they give it up", True, lambda: post(kim, "release")),
        ("the first controller takes it again", True, lambda: post(dana, "request")),
        ("the controller's page says it is there", False, lambda: dana.post("/share/heartbeat")),
        ("the controller goes away", False, lambda: quiet_for(db_session, "Dana", 60)),
        ("the controller comes back", False, lambda: dana.post("/share/heartbeat")),
        ("the agent logs", False, lambda: send(ev.log(next(seq), 1))),
        ("the agent starts a step", False, lambda: send(ev.step_started(next(seq), new_step_id(), 2))),
        ("the SDK polls for nothing", False, poll),
        ("instruct", True, lambda: ask("instruct", "instruct", "Be brief.")),
        ("it is delivered", True, poll),
        ("the SDK polls again", False, poll),
        ("it is received", True, lambda: control("instruction_received", intervention_id=ids["instruct"])),
        ("it is read", True, lambda: control("instruction_read", intervention_ids=[ids["instruct"]])),
        ("pause", True, lambda: ask("pause", "pause")),
        ("the agent holds", True, lambda: send(ev.control_paused(next(seq), ids["pause"], 1000))),
        ("the pause expires", True, lambda: control(
            "pause_expired", intervention_id=ids["pause"], reason="max_pause", paused_ms=5)),
        ("resume", True, lambda: ask("resume", "resume")),
        ("the agent goes on", True, lambda: control(
            "resumed", intervention_id=ids["resume"], paused_ms=0)),
        ("a second pause", True, lambda: ask("pause 2", "pause")),
        ("a resume overtakes it", True, lambda: ask("resume 2", "resume")),
        ("the pause is cancelled", True, lambda: control(
            "resumed", intervention_id=ids["resume 2"], paused_ms=0)),
        ("a last instruction", True, lambda: ask("late", "instruct", "Stop.")),
        ("the controller's link expires", True, lambda: expire("dana")),
        ("two new controller links are made", False, lambda: [link("lee"), link("kim")]),
        ("somebody joins with one", True, lambda: come(lee, "lee", "Lee")),
        ("somebody else joins with the other", False, lambda: come(kim, "kim", "Kim")),
        ("they ask too", True, lambda: post(kim, "request")),
        ("the new controller leaves for another link", True, lambda: come(lee, "sam", "Lee")),
        ("the one who had asked takes it", True, lambda: post(kim, "request")),
        ("their link is revoked", True, lambda: revoke("kim")),
        ("it is revoked again", False, lambda: revoke("kim")),
        ("the run ends", True, lambda: send(ev.execution_completed(next(seq), 9000))),
    ]  # fmt: skip

    def look() -> tuple[int, Any]:
        shown = {**sam.get("/share/control").json(), "sdk_last_poll_at": None}
        return sam.get("/share/hint").json()["control_revision"], (
            shown,
            sam.get("/share/interventions").json(),
        )

    revision, shown = look()
    for what, moves, act in steps:
        act()
        before, shown_before = revision, shown
        revision, shown = look()
        assert (shown != shown_before) is moves, what  # what a person sees
        assert (revision > before) is moves, what  # and what the hint says about it
        assert revision >= before, what


def test_only_the_controller_can_control(
    db_client: TestClient, db_session: Session, gateway: FastAPI, execution: Execution
) -> None:
    pause = {"action": "pause", "client_request_id": "a"}
    dana, sam, kim = browser(gateway), browser(gateway), browser(gateway)
    controller = mint(db_client, execution, "controller")
    in_control = join(dana, controller.token).json()["participant"]
    join(sam, mint(db_client, execution).token, "Sam")
    join(kim, controller.token, "Kim")
    assert_error(sam.post("/share/interventions", json=pause), 403, "forbidden")
    refused = kim.post("/share/interventions", json=pause)
    assert_error(refused, 409, "not_in_control")
    assert refused.json()["error"]["details"] == {"controller": in_control}
    assert db_session.get(RunControl, execution.id).state == "running"

    first, again = (dana.post("/share/interventions", json=pause) for _ in range(2))
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.json()["id"] == again.json()["id"]
    second_pause = {**pause, "client_request_id": "b"}
    assert_error(dana.post("/share/interventions", json=second_pause), 409, "invalid_control_transition")

    # Whether they have control is checked before whether it is possible, and after whether the run is over.
    # A request that was already made is answered as before, whoever has control by now.
    assert dana.post("/share/control/release").status_code == 200
    refused = dana.post("/share/interventions", json=second_pause)
    assert_error(refused, 409, "not_in_control")
    assert refused.json()["error"]["details"] == {"controller": None}
    assert dana.post("/share/interventions", json=pause).json()["id"] == first.json()["id"]
    execution.status = "completed"
    db_session.flush()
    for client in (dana, kim):
        response = client.post("/share/interventions", json=second_pause)
        assert_error(response, 409, "execution_already_terminal")


# Who has control


class Room:
    """One run with people on it, each in a browser of their own."""

    def __init__(self, main: TestClient, gateway: FastAPI, session: Session, execution: Execution) -> None:
        self.main, self.gateway, self.session, self.execution = main, gateway, session, execution
        self.links = {role: mint(main, execution, role) for role in ("controller", "viewer")}
        self.browsers: dict[str, TestClient] = {}
        self.ids: dict[str, str] = {}

    def enter(self, name: str, link: ShareLinkCreated | None = None, browser_of: str | None = None) -> None:
        """Through the controller link, unless another one is named."""
        client = self.browsers[browser_of] if browser_of else browser(self.gateway)
        response = join(client, (link or self.links["controller"]).token, name)
        assert response.status_code == 200, response.text
        self.browsers[name] = client
        self.ids.setdefault(name, response.json()["participant"]["id"])

    def post(self, name: str, path: str, body: dict | None = None) -> Response:
        return self.browsers[name].post(f"/share/control/{path}", json=body)

    def ask(self, name: str) -> RunControlSchema:
        return self._done(self.post(name, "request"))

    def hand_off(self, name: str, to: str) -> RunControlSchema:
        return self._done(self.post(name, "hand-off", {"participant_id": self.ids[to]}))

    def release(self, name: str) -> RunControlSchema:
        return self._done(self.post(name, "release"))

    def _done(self, response: Response) -> RunControlSchema:
        assert response.status_code == 200, response.text
        answer = validate(RunControlSchema, response.content)
        assert answer == self.control  # the same as everybody else sees from now on
        return answer

    @property
    def control(self) -> RunControlSchema:
        response = self.main.get(f"/api/v1/executions/{self.execution.id}/control")
        return validate(RunControlSchema, response.content)

    @property
    def controller(self) -> str | None:
        controller = self.control.controller
        return controller.display_name if controller else None

    @property
    def waiting(self) -> list[str]:
        return [request.participant.display_name for request in self.control.control_requests]

    @property
    def changes(self) -> list[tuple[str, str | None, str | None]]:
        """(why, who has control, who had it), oldest first."""
        response = self.main.get(f"/api/v1/executions/{self.execution.id}/control/changes")
        page = validate(Page[ControlChange], response.content)
        assert [change.ordinal for change in page.items] == list(range(1, page.total + 1))
        name = lambda person: person and person.display_name  # noqa: E731
        return [(c.reason, name(c.controller), name(c.previous_controller)) for c in page.items]


@pytest.fixture
def room(db_client: TestClient, gateway: FastAPI, db_session: Session, execution: Execution) -> Room:
    return Room(db_client, gateway, db_session, execution)


def test_control_goes_to_whoever_asks_first_once_nobody_is_there_to_give_it(room: Room) -> None:
    for name in ("Dana", "Sam", "Kim"):
        room.enter(name)
    assert (room.controller, room.waiting) == ("Dana", [])
    asked = room.ask("Sam").control_requests
    assert room.ask("Sam").control_requests == asked  # asking again changes nothing
    room.ask("Kim")
    room.ask("Dana")  # who has it already
    assert (room.controller, room.waiting) == ("Dana", ["Sam", "Kim"])

    quiet_for(room.session, "Dana", 31)
    assert presence_of(room.main, room.execution).lease_remaining_ms == 0
    assert (room.controller, room.waiting) == ("Dana", ["Sam", "Kim"])  # nothing happens by itself
    room.ask("Kim")
    assert (room.controller, room.waiting) == ("Kim", ["Sam"])
    room.ask("Dana")  # back again, and one of those who wait
    assert (room.controller, room.waiting) == ("Kim", ["Sam", "Dana"])
    assert room.changes == [("joined", "Dana", None), ("taken", "Kim", "Dana")]


def test_somebody_who_was_away_can_go_on_if_nobody_took_control(room: Room) -> None:
    room.enter("Dana")
    room.enter("Sam")
    quiet_for(room.session, "Dana", 3600)
    pause = {"action": "pause", "client_request_id": "a"}
    assert room.browsers["Dana"].post("/share/interventions", json=pause).status_code == 201
    room.ask("Sam")  # too late: they are here again
    assert (room.controller, room.waiting) == ("Dana", ["Sam"])


def test_control_can_be_handed_to_anybody_who_may_have_it(room: Room, auth: dict) -> None:
    for name in ("Dana", "Sam", "Kim"):
        room.enter(name)
    room.ask("Sam")
    pause = {"action": "pause", "client_request_id": "a"}
    assert room.browsers["Dana"].post("/share/interventions", json=pause).status_code == 201
    before = room.control
    room.hand_off("Dana", "Dana")
    assert room.control == before

    room.hand_off("Dana", "Kim")  # who never asked
    assert (room.controller, room.waiting) == ("Kim", ["Sam"])
    room.hand_off("Kim", "Sam")
    assert (room.controller, room.waiting) == ("Sam", [])
    assert room.changes == [
        ("joined", "Dana", None), ("handed_off", "Kim", "Dana"), ("handed_off", "Sam", "Kim"),
    ]  # fmt: skip

    # The run does not notice: the pause stands, the SDK gets it and nothing else, and Sam can take it back.
    assert room.control.state == before.state == "pause_requested"
    commands = room.main.get(f"/api/v1/executions/{room.execution.id}/commands", headers=auth).json()
    assert [command["action"] for command in commands["commands"]] == ["pause"]
    resume = {"action": "resume", "client_request_id": "a"}
    assert room.browsers["Sam"].post("/share/interventions", json=resume).status_code == 201


def test_control_is_not_handed_to_somebody_who_cannot_have_it(room: Room) -> None:
    for name in ("Dana", "Sam"):
        room.enter(name)
    room.enter("Vic", room.links["viewer"])
    room.enter("Kim", mint(room.main, room.execution, "controller"))
    room.enter("Kim again", room.links["viewer"], browser_of="Kim")
    ended = mint(room.main, room.execution, "controller")
    room.enter("Lee", ended)
    room.main.delete(f"/api/v1/executions/{room.execution.id}/share-links/{ended.link.id}")

    for name in ("Vic", "Kim", "Kim again", "Lee"):
        to = {"participant_id": room.ids[name]}
        assert_error(room.post("Dana", "hand-off", to), 409, "conflict")
    nobody = {"participant_id": "ptc_" + "0" * 32}
    assert_error(room.post("Dana", "hand-off", nobody), 404, "not_found")
    for body in ({}, {"participant_id": "Sam"}, {"participant_id": None}):
        assert_error(room.post("Dana", "hand-off", body), 422, "validation_error")
    refused = room.post("Sam", "hand-off", {"participant_id": room.ids["Sam"]})
    assert_error(refused, 409, "not_in_control")
    assert refused.json()["error"]["details"]["controller"]["id"] == room.ids["Dana"]
    assert (room.controller, room.changes) == ("Dana", [("joined", "Dana", None)])


def test_control_can_be_given_up(room: Room) -> None:
    for name in ("Dana", "Sam"):
        room.enter(name)
    room.ask("Sam")
    refused = room.post("Sam", "release")
    assert_error(refused, 409, "not_in_control")
    assert refused.json()["error"]["details"]["controller"]["id"] == room.ids["Dana"]

    room.release("Dana")
    assert (room.controller, room.waiting) == (None, ["Sam"])  # who has to ask again
    refused = room.post("Dana", "release")
    assert_error(refused, 409, "not_in_control")
    assert refused.json()["error"]["details"] == {"controller": None}
    room.enter("Dana", browser_of="Dana")  # opening the link again does not bring it back
    assert (room.controller, presence_of(room.main, room.execution).lease_remaining_ms) == (None, None)

    room.enter("Vic", room.links["viewer"])
    assert room.controller is None
    room.enter("Kim")
    assert (room.controller, room.waiting) == ("Kim", ["Sam"])
    room.release("Kim")
    room.ask("Sam")
    assert (room.controller, room.waiting) == ("Sam", [])
    assert room.changes == [
        ("joined", "Dana", None), ("released", None, "Dana"),
        ("joined", "Kim", None), ("released", None, "Kim"),
        ("taken", "Sam", None),
    ]  # fmt: skip


@pytest.mark.parametrize("how", ["revoked", "expired", "another run", "another link of this run"])
def test_control_and_requests_end_with_the_seat(room: Room, how: str) -> None:
    theirs = mint(room.main, room.execution, "controller")
    for name in ("Dana", "Sam"):
        room.enter(name, theirs)
    room.enter("Kim")
    room.ask("Sam")
    room.ask("Kim")
    if how == "revoked":
        room.main.delete(f"/api/v1/executions/{room.execution.id}/share-links/{theirs.link.id}")
    elif how == "expired":
        room.session.get(ShareLink, theirs.link.id).expires_at = utcnow()
        room.session.flush()
    else:
        run = room.execution if "this run" in how else make_controllable_execution(room.session)
        for name in ("Dana", "Sam"):
            old = {"Cookie": f"{COOKIE}={room.browsers[name].cookies[COOKIE]}"}
            room.enter(f"{name} again", mint(room.main, run), browser_of=name)
            # The old cookie still answers, but it gives nothing back.
            late = browser(room.gateway).post("/share/control/request", headers=old)
            assert_error(late, 409, "conflict")
    assert (room.controller, room.waiting) == (None, ["Kim"])
    assert room.changes == [("joined", "Dana", None)]  # losing it leaves no row
    room.ask("Kim")
    assert room.changes[1:] == [("taken", "Kim", None)]


def test_control_of_two_runs_does_not_mix(room: Room) -> None:
    """The same browser gives up its seat on one run by joining another, and has control there instead."""
    other = Room(room.main, room.gateway, room.session, make_controllable_execution(room.session))
    room.enter("Dana")
    other.browsers["Dana"] = room.browsers["Dana"]
    other.enter("Dana elsewhere", browser_of="Dana")
    assert (room.controller, other.controller) == (None, "Dana elsewhere")
    assert (room.changes, other.changes) == (
        [("joined", "Dana", None)], [("joined", "Dana elsewhere", None)],
    )  # fmt: skip


@pytest.mark.parametrize("given_up", [False, True])
def test_nothing_changes_hands_after_the_run_has_ended(room: Room, auth: dict, given_up: bool) -> None:
    for name in ("Dana", "Sam"):
        room.enter(name)
    room.enter("Vic", room.links["viewer"])
    room.ask("Sam")
    if given_up:
        room.release("Dana")
    before, last = room.changes, None if given_up else "Dana"
    post_events(room.main, auth, room.execution.id, [ev.execution_completed(1, 100)])

    assert (room.controller, room.waiting) == (last, [])
    room.enter("Kim")  # the link still lets people in to look at the run
    quiet_for(room.session, "Dana", 60)
    to_sam = {"participant_id": room.ids["Sam"]}
    for name in ("Dana", "Sam", "Kim"):
        for path, body in (("request", None), ("hand-off", to_sam), ("release", None)):
            assert_error(room.post(name, path, body), 409, "execution_already_terminal")
    for path, body in (("request", None), ("hand-off", to_sam), ("release", None)):
        assert_error(room.post("Vic", path, body), 403, "forbidden")
    assert (room.controller, room.changes) == (last, before)
    room.main.delete(f"/api/v1/executions/{room.execution.id}/share-links/{room.links['controller'].link.id}")
    assert room.controller is None


def test_the_list_of_changes(room: Room) -> None:
    ordinary = make_execution(room.session, make_agent(room.session))
    empty = room.main.get(f"/api/v1/executions/{ordinary.id}/control/changes")
    assert (empty.status_code, empty.json()["total"]) == (200, 0)
    missing = room.main.get(f"/api/v1/executions/exe_{'0' * 32}/control/changes")
    assert_error(missing, 404, "not_found")

    room.enter("Dana")
    room.enter("Vic", room.links["viewer"])
    room.release("Dana")
    room.ask("Dana")
    url, query = f"/api/v1/executions/{room.execution.id}/control/changes", "?limit=1&offset=1"
    for path in ("", query):  # a viewer sees the same as the dashboard
        shared = room.browsers["Vic"].get(f"/share/control/changes{path}")
        assert shared.json() == room.main.get(f"{url}{path}").json()
    (second,) = shared.json()["items"]
    assert (second["ordinal"], second["reason"], shared.json()["total"]) == (2, "released", 3)


# Who is here


def test_everybody_on_a_run_learns_who_is_here(
    db_client: TestClient, db_session: Session, gateway: FastAPI, execution: Execution
) -> None:
    dana, sam = browser(gateway), browser(gateway)
    other_run = make_controllable_execution(db_session)
    join(browser(gateway), mint(db_client, other_run).token, "Somebody on another run")
    assert presence_of(db_client, execution).model_dump() == {
        "execution_id": execution.id, "people": [], "lease_remaining_ms": None,
    }  # fmt: skip

    people = [
        join(dana, mint(db_client, execution, "controller").token).json()["participant"],
        join(sam, mint(db_client, execution).token, "Sam").json()["participant"],
    ]
    for client in (sam, dana):  # in the order they joined, whoever asks
        answer = client.post("/share/heartbeat")
        assert answer.status_code == 200, answer.text
        validate(Presence, answer.content)
        assert (answer.json()["execution_id"], answer.json()["people"]) == (execution.id, people)
    assert answer.json()["lease_remaining_ms"] == 30_000  # Dana has control, and has just been heard from
    shown = db_client.get(f"/api/v1/executions/{execution.id}/presence").json()
    assert shown["people"] == people
    assert 0 < shown["lease_remaining_ms"] <= 30_000
    assert_error(db_client.get("/api/v1/executions/exe_0/presence"), 404, "not_found")


def test_a_person_is_away_30_seconds_after_their_last_sign_of_life(
    db_client: TestClient, db_session: Session, gateway: FastAPI, execution: Execution
) -> None:
    dana, sam = browser(gateway), browser(gateway)
    join(dana, mint(db_client, execution, "controller").token)
    join(sam, mint(db_client, execution).token, "Sam")

    quiet_for(db_session, "Dana", 20)
    presence = presence_of(db_client, execution)
    assert names(presence) == ["Dana", "Sam"]
    assert 9_000 < presence.lease_remaining_ms <= 10_000

    quiet_for(db_session, "Dana", 30)
    presence = presence_of(db_client, execution)
    assert (names(presence), presence.lease_remaining_ms) == (["Sam"], 0)
    # Being away does not end control: it is still Dana's, and still works.
    assert db_client.get(f"/api/v1/executions/{execution.id}/control").json()["controller"] is not None
    pause = {"action": "pause", "client_request_id": "a"}
    assert dana.post("/share/interventions", json=pause).status_code == 201
    assert names(presence_of(db_client, execution)) == ["Dana", "Sam"]


def test_joining_and_every_post_are_signs_of_life_and_looking_is_not(
    db_client: TestClient, db_session: Session, gateway: FastAPI, execution: Execution
) -> None:
    """A refused request says "I am here" just as well as one that is granted."""
    sam, viewer = browser(gateway), mint(db_client, execution)
    join(sam, viewer.token, "Sam")
    pause = {"action": "pause", "client_request_id": "a"}
    signs = {
        "a heartbeat": (200, lambda: sam.post("/share/heartbeat")),
        "joining again": (200, lambda: join(sam, viewer.token, "Sam")),
        "a refused request": (403, lambda: sam.post("/share/interventions", json=pause)),
        "a request that makes no sense": (422, lambda: sam.post("/share/interventions", json={})),
    }
    for what, (status, act) in signs.items():
        quiet_for(db_session, "Sam", 60)
        assert names(presence_of(db_client, execution)) == []
        assert act().status_code == status, what
        assert names(presence_of(db_client, execution)) == ["Sam"], what

    quiet_for(db_session, "Sam", 60)
    for method, path in SEAT_ROUTES:
        if method == "GET" and path != "/share/stream":
            assert sam.get(path).status_code == 200
    assert names(presence_of(db_client, execution)) == []


@pytest.mark.parametrize("role", ["viewer", "controller"])
@pytest.mark.parametrize("how", ["revoked", "expired", "another run", "another link of this run"])
def test_somebody_who_has_lost_their_seat_is_gone_at_once(
    db_client: TestClient, db_session: Session, gateway: FastAPI, execution: Execution, role: str, how: str
) -> None:
    dana, link = browser(gateway), mint(db_client, execution, role)
    join(dana, link.token)
    cookie = {"Cookie": f"{COOKIE}={dana.cookies[COOKIE]}"}
    assert names(presence_of(db_client, execution)) == ["Dana"]

    if how == "revoked":
        db_client.delete(f"/api/v1/executions/{execution.id}/share-links/{link.link.id}")
    elif how == "expired":
        db_session.get(ShareLink, link.link.id).expires_at = utcnow()
        db_session.flush()
    else:
        run = execution if how == "another link of this run" else make_controllable_execution(db_session)
        assert join(dana, mint(db_client, run).token, "Dana again").status_code == 200
        assert names(presence_of(db_client, run)) == ["Dana again"]
        # A request that was still on its way with the old cookie does not bring the old seat back.
        assert browser(gateway).post("/share/heartbeat", headers=cookie).status_code == 200
    assert "Dana" not in names(presence_of(db_client, execution))
    assert presence_of(db_client, execution).lease_remaining_ms is None  # nobody has control any more


def test_a_seat_is_only_given_up_for_one_that_was_really_taken(
    db_client: TestClient, db_session: Session, gateway: FastAPI, execution: Execution
) -> None:
    dana, sam = browser(gateway), browser(gateway)
    controller, viewer = mint(db_client, execution, "controller"), mint(db_client, execution)
    join(dana, controller.token)
    first = join(sam, viewer.token, "Sam").json()
    old_cookie = {"Cookie": f"{COOKIE}={sam.cookies[COOKIE]}"}
    ended = mint(db_client, execution, "controller")
    db_client.delete(f"/api/v1/executions/{execution.id}/share-links/{ended.link.id}")
    assert_error(join(sam, ended.token, "Sam"), 401, "unauthorized")
    assert names(presence_of(db_client, execution)) == ["Dana", "Sam"]

    # Sam looks at another run, and somehow comes back with the cookie of the seat that was given up.
    assert join(sam, mint(db_client, make_controllable_execution(db_session)).token, "Sam").status_code == 200
    assert names(presence_of(db_client, execution)) == ["Dana"]
    back = browser(gateway).post(
        "/share/join",
        json={"display_name": "Sam is back"},
        headers={**old_cookie, "Authorization": f"Bearer {viewer.token}"},
    )
    assert back.status_code == 200, back.text
    assert back.json()["participant"]["id"] != first["participant"]["id"]
    assert names(presence_of(db_client, execution)) == ["Dana", "Sam is back"]


def test_presence_after_the_end_and_on_an_ordinary_run(
    db_client: TestClient, db_session: Session, gateway: FastAPI, execution: Execution
) -> None:
    """People can go on looking at a run that has ended, but there is no control left to take."""
    dana, sam = browser(gateway), browser(gateway)
    join(dana, mint(db_client, execution, "controller").token)
    execution.status = "completed"
    db_session.flush()
    ended = validate(Presence, dana.post("/share/heartbeat").content)
    assert (names(ended), ended.lease_remaining_ms) == (["Dana"], None)

    ordinary = make_execution(db_session, make_agent(db_session))
    join(sam, mint(db_client, ordinary).token, "Sam")
    watched = validate(Presence, sam.post("/share/heartbeat").content)
    assert (names(watched), watched.lease_remaining_ms) == (["Sam"], None)


@pytest.mark.parametrize("path", ["/share/join", "/share/interventions", "/share/control/hand-off"])
def test_bodies_must_be_small_valid_json(
    db_client: TestClient, gateway: FastAPI, execution: Execution, path: str
) -> None:
    controller = mint(db_client, execution, "controller")
    dana = browser(gateway)
    participant = join(dana, controller.token).json()["participant"]["id"]
    good = {
        "/share/join": '{"display_name": "Dana"}',
        "/share/interventions": '{"action": "pause", "client_request_id": "a"}',
        "/share/control/hand-off": f'{{"participant_id": "{participant}"}}',
    }[path]

    def post(content: str, content_type: str | None) -> Response:
        headers = {"Authorization": f"Bearer {controller.token}"}
        if content_type:
            headers["Content-Type"] = content_type
        return dana.post(path, content=content, headers=headers)

    # What a form on another site can send without the browser asking first.
    for content_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", None):
        assert_error(post(good, content_type), 400, "bad_request")
    assert_error(post(good + " " * MAX_BODY_BYTES, "application/json"), 400, "bad_request")
    for broken in ("{", "[]", "", '{"unexpected": 1}'):
        assert_error(post(broken, "application/json"), 422, "validation_error")
    assert post(good, "application/json; charset=utf-8").status_code in (200, 201)


# The sweep: nothing answers without the right credentials


def request(client: TestClient, method: str, path: str, **kwargs: Any) -> Response:
    return client.request(method, path, follow_redirects=False, **kwargs)


def bad_requests(path: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """The same request with nothing, a broken body and a broken query. None may get further than 401."""
    yield path, {}
    yield path, {"content": "{", "headers": {"Content-Type": "application/json"}}
    yield path, {"content": "x" * (MAX_BODY_BYTES + 1), "headers": {"Content-Type": "text/plain"}}
    yield f"{path}?limit=nope&after_seq=-1", {}


def test_every_gateway_route_is_classified(gateway: FastAPI) -> None:
    served = {(method, route.path) for route in router.routes for method in route.methods}
    assert served == set(GATEWAY_ROUTES)
    assert len(gateway.routes) == 1  # the share router, and no docs or schema next to it
    assert not any("{" in path for _, path in served)  # the run is never named in a request
    paths = set(gateway.openapi()["paths"])
    assert paths == {f"/api/v1{path}" for _, path in GATEWAY_ROUTES}


@pytest.mark.parametrize(("method", "path"), GATEWAY_ROUTES, ids=lambda value: value.strip("/"))
def test_no_route_answers_without_credentials(gateway: FastAPI, method: str, path: str) -> None:
    stranger = browser(gateway)
    for url, extra in bad_requests(path):
        assert_error(request(stranger, method, url, **extra), 401, "unauthorized")
    for other in METHODS:
        if (other, path) not in GATEWAY_ROUTES:
            assert request(stranger, other, path).status_code == 405, other
    assert request(stranger, method, f"{path}/").status_code == 404  # and no redirect


def test_the_wrong_credentials_are_no_credentials(
    db_client: TestClient, db_session: Session, gateway: FastAPI, auth: dict, execution: Execution
) -> None:
    viewer = mint(db_client, execution)
    ended: dict[str, tuple[str, str]] = {}  # why -> (link token, participant cookie)
    for why in ("revoked", "expired"):
        created, client = mint(db_client, execution), browser(gateway)
        assert join(client, created.token).status_code == 200
        ended[why] = (created.token, client.cookies[COOKIE])
        link = db_session.get(ShareLink, created.link.id)
        if why == "revoked":
            db_client.delete(f"/api/v1/executions/{execution.id}/share-links/{link.id}")
        else:
            link.expires_at = utcnow()
            db_session.flush()

    wrong_for_a_seat = {
        "the ingestion key": {"headers": auth},
        "a link token": {"headers": {"Authorization": f"Bearer {viewer.token}"}},
        "a link token as the cookie": {"headers": {"Cookie": f"{COOKIE}={viewer.token}"}},
        "an invented cookie": {"headers": {"Cookie": f"{COOKIE}=guess"}},
        "an empty cookie": {"headers": {"Cookie": f"{COOKIE}="}},
        **{why: {"headers": {"Cookie": f"{COOKIE}={cookie}"}} for why, (_, cookie) in ended.items()},
    }
    for (method, path), (why, extra) in itertools.product(SEAT_ROUTES, wrong_for_a_seat.items()):
        response = request(browser(gateway), method, path, **extra)
        assert response.status_code == 401, f"{method} {path} with {why}"

    seated = browser(gateway)
    join(seated, viewer.token)
    wrong_for_joining = {
        "the ingestion key": auth,
        "a seat": {},
        "another scheme": {"Authorization": f"Basic {viewer.token}"},
        "no scheme": {"Authorization": viewer.token},
        **{why: {"Authorization": f"Bearer {token}"} for why, (token, _) in ended.items()},
    }
    for why, headers in wrong_for_joining.items():
        response = seated.post("/share/join", json={"display_name": "Mallory"}, headers=headers)
        assert response.status_code == 401, why


def test_nothing_of_the_dashboard_or_the_docs_is_served(
    db_client: TestClient, gateway: FastAPI, auth: dict, execution: Execution
) -> None:
    """Even to a controller who also knows the ingestion key."""
    dana = browser(gateway)
    join(dana, mint(db_client, execution, "controller").token)
    ids = {"execution_id": execution.id, "agent_id": execution.agent_id}
    paths = [
        re.sub(r"\{(\w+)\}", lambda match: ids.get(match[1], "x"), path)
        for path in db_client.app.openapi()["paths"]
    ]
    assert len(paths) >= 20
    outside = ["/", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json", "/api/v1", "/api/v1/share"]
    for method, path in itertools.product(METHODS, [*paths, *outside]):
        response = request(dana, method, f"http://share.test{path}", headers=auth)
        assert response.status_code == 404, f"{method} {path}"


def test_the_main_api_does_not_know_the_share_api(
    db_client: TestClient, gateway: FastAPI, execution: Execution
) -> None:
    dana = browser(gateway)
    join(dana, mint(db_client, execution, "controller").token)
    cookie = {"Cookie": f"{COOKIE}={dana.cookies[COOKIE]}"}
    for method, path in GATEWAY_ROUTES:
        assert request(db_client, method, f"/api/v1{path}", headers=cookie).status_code == 404
    commands = db_client.get(f"/api/v1/executions/{execution.id}/commands", headers=cookie)
    assert_error(commands, 401, "unauthorized")  # the cookie is not the ingestion key


def test_a_participant_reaches_only_the_run_of_their_link(
    db_client: TestClient, db_session: Session, gateway: FastAPI, auth: dict, execution: Execution
) -> None:
    other = make_controllable_execution(db_session)
    post_events(db_client, auth, other.id, [ev.log(1, message="secret of the other run")])
    dana, sam = browser(gateway), browser(gateway)
    join(dana, mint(db_client, execution, "controller").token)
    sam_elsewhere = join(sam, mint(db_client, other, "controller").token, "Sam").json()["participant"]["id"]
    needs_a_body = {("POST", "/share/interventions"), ("POST", "/share/control/hand-off")}
    for query in ("", f"?execution_id={other.id}"):
        for method, path in SEAT_ROUTES:
            if path != "/share/stream" and (method, path) not in needs_a_body:
                response = request(dana, method, f"{path}{query}")
                assert response.status_code == 200
                assert other.id not in response.text and "secret" not in response.text
    body = {"action": "pause", "client_request_id": "a", "execution_id": other.id}
    assert_error(dana.post("/share/interventions", json=body), 422, "validation_error")
    assert dana.post("/share/control/request").status_code == 200  # the loop above gave control up
    to_sam = dana.post("/share/control/hand-off", json={"participant_id": sam_elsewhere})
    assert_error(to_sam, 404, "not_found")
    there = db_session.get(RunControl, other.id)
    assert (there.state, there.controller_id) == ("running", sam_elsewhere)


@pytest.mark.parametrize(
    "address", ["/share/events?after_seq=3000000000", f"/share/interventions?offset={10**30}"]
)
def test_a_number_too_large_for_the_database_is_refused(
    db_client: TestClient, gateway: FastAPI, execution: Execution, address: str
) -> None:
    person = browser(gateway)
    assert join(person, mint(db_client, execution).token).status_code == 200
    assert_error(person.get(address), 422, "validation_error")
