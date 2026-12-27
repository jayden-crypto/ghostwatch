"""Share links and the share gateway (contract §13, §14), above all what they must refuse."""

import itertools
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
from app.schemas.run_control import Intervention, Presence, ShareLinkCreated, ShareSession, StreamHint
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
    assert attempt(execution).status_code == 201
    assert_error(attempt(execution), 409, "controller_link_exists")
    assert_error(
        db_client.post("/api/v1/executions/exe_0/share-links", json={"role": "viewer"}), 404, "not_found"
    )
    for body in ({}, {"role": "owner"}, {"role": "viewer", "expires_in_ms": 0},
                 {"role": "viewer", "expires_in_ms": 7 * 24 * 3_600_000 + 1}):  # fmt: skip
        response = db_client.post(f"/api/v1/executions/{execution.id}/share-links", json=body)
        assert_error(response, 422, "validation_error")


def test_a_revoked_or_expired_controller_link_makes_room_for_a_new_one(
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

    second = db_session.get(ShareLink, mint(db_client, execution, "controller").link.id)
    second.created_at, second.expires_at = (utcnow() - timedelta(minutes=minutes) for minutes in (2, 1))
    db_session.flush()
    third = mint(db_client, execution, "controller").link
    assert second.revoked_at == second.expires_at
    assert third.revoked_at is None

    other = make_controllable_execution(db_session)
    wrong_run = db_client.delete(f"/api/v1/executions/{other.id}/share-links/{third.id}")
    assert_error(wrong_run, 404, "not_found")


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


def test_a_controller_link_has_one_seat_and_a_viewer_link_many(
    db_client: TestClient, gateway: FastAPI, execution: Execution
) -> None:
    controller, viewer = mint(db_client, execution, "controller"), mint(db_client, execution)
    dana, sam, kim = browser(gateway), browser(gateway), browser(gateway)
    first = join(dana, controller.token).json()
    assert_error(join(sam, controller.token, "Sam"), 409, "controller_link_claimed")
    assert join(dana, controller.token, "Somebody else").json() == first  # the same browser comes back

    ids = {join(client, viewer.token, "Sam").json()["participant"]["id"] for client in (sam, kim, sam)}
    assert len(ids) == 2
    links = {
        link["role"]: link
        for link in db_client.get(f"/api/v1/executions/{execution.id}/share-links").json()["items"]
    }
    assert (links["controller"]["claimed_by"]["display_name"], links["controller"]["participant_count"]) == (
        "Dana",
        1,
    )
    assert (links["viewer"]["claimed_by"], links["viewer"]["participant_count"]) == (None, 2)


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
    sam, dana, kim = (browser(gateway) for _ in range(3))
    links: dict[str, ShareLinkCreated] = {"sam": mint(db_client, execution)}
    join(sam, links["sam"].token, "Sam")
    ids: dict[str, str] = {}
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

    def expire(name: str) -> None:
        db_session.get(ShareLink, links[name].link.id).expires_at = utcnow()
        db_session.flush()

    def revoke(name: str) -> None:
        db_client.delete(f"/api/v1/executions/{execution.id}/share-links/{links[name].link.id}")

    steps = [
        ("another viewer joins", False, lambda: join(browser(gateway), links["sam"].token, "Lee")),
        ("a controller link is made", False, lambda: link("dana")),
        ("it is claimed", True, lambda: join(dana, links["dana"].token)),
        ("the controller joins again", False, lambda: join(dana, links["dana"].token)),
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
        ("a new controller link is made", False, lambda: link("kim")),
        ("it is claimed too", True, lambda: join(kim, links["kim"].token, "Kim")),
        ("it is revoked", True, lambda: revoke("kim")),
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
    dana, sam = browser(gateway), browser(gateway)
    join(dana, mint(db_client, execution, "controller").token)
    join(sam, mint(db_client, execution).token, "Sam")
    assert_error(sam.post("/share/interventions", json=pause), 403, "forbidden")
    assert db_session.get(RunControl, execution.id).state == "running"

    first, again = (dana.post("/share/interventions", json=pause) for _ in range(2))
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.json()["id"] == again.json()["id"]
    second_pause = {**pause, "client_request_id": "b"}
    assert_error(dana.post("/share/interventions", json=second_pause), 409, "invalid_control_transition")
    execution.status = "completed"
    db_session.flush()
    assert_error(dana.post("/share/interventions", json=second_pause), 409, "execution_already_terminal")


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
    lease = presence_of(db_client, execution).lease_remaining_ms
    # An ended link leaves nobody in control. After a change of links the run still has its controller,
    # who is away.
    assert lease == (0 if role == "controller" and "another" in how else None)


def test_a_seat_is_only_given_up_for_one_that_was_really_taken(
    db_client: TestClient, db_session: Session, gateway: FastAPI, execution: Execution
) -> None:
    dana, sam = browser(gateway), browser(gateway)
    controller, viewer = mint(db_client, execution, "controller"), mint(db_client, execution)
    join(dana, controller.token)
    first = join(sam, viewer.token, "Sam").json()
    old_cookie = {"Cookie": f"{COOKIE}={sam.cookies[COOKIE]}"}
    assert_error(join(sam, controller.token, "Sam"), 409, "controller_link_claimed")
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


@pytest.mark.parametrize("path", ["/share/join", "/share/interventions"])
def test_bodies_must_be_small_valid_json(
    db_client: TestClient, gateway: FastAPI, execution: Execution, path: str
) -> None:
    controller = mint(db_client, execution, "controller")
    dana = browser(gateway)
    join(dana, controller.token)
    good = (
        '{"display_name": "Dana"}'
        if path == "/share/join"
        else '{"action": "pause", "client_request_id": "a"}'
    )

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
    dana = browser(gateway)
    join(dana, mint(db_client, execution, "controller").token)
    for query in ("", f"?execution_id={other.id}"):
        for method, path in SEAT_ROUTES:
            if path != "/share/stream" and (method, path) != ("POST", "/share/interventions"):
                response = request(dana, method, f"{path}{query}")
                assert response.status_code == 200
                assert other.id not in response.text and "secret" not in response.text
    body = {"action": "pause", "client_request_id": "a", "execution_id": other.id}
    assert_error(dana.post("/share/interventions", json=body), 422, "validation_error")
    assert db_session.get(RunControl, other.id).state == "running"
