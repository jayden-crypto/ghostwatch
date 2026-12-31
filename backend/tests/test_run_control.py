"""Run control (contract §5, §8, §14): requests, the SDK's poll, and what its events confirm."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import Anomaly, Execution, Participant, RunControl, Step
from app.schemas.common import Page
from app.schemas.events import Checkpoint
from app.schemas.investigations import Investigation as InvestigationSchema
from app.schemas.run_control import CommandBatch, Intervention, InterventionCreate
from app.schemas.run_control import RunControl as RunControlSchema
from app.services import control as service
from app.services import ingest
from app.services.anomaly.baseline import load_uncounted_time
from app.sweeper import sweep_stale_executions
from app.timeutil import utcnow
from tests import events as ev
from tests.events import post_events
from tests.factories import (
    T0,
    make_agent,
    make_controllable_execution,
    make_execution,
    make_intervention,
    make_participant,
    make_share_link,
    make_step,
)
from tests.test_conformance import validate

NOW = T0 + timedelta(minutes=10)
STATES = ("running", "pause_requested", "paused", "resume_requested", "pause_expired")


class Run:
    """A controllable run with a controller, driven through the same calls a person and an SDK make."""

    def __init__(self, client: TestClient, session: Session, auth: dict[str, str]) -> None:
        self.client, self.session, self.auth = client, session, auth
        self.execution = make_controllable_execution(session)
        self.url = f"/api/v1/executions/{self.execution.id}"
        self.link = make_share_link(session, self.execution, role="controller")
        self.dana = make_participant(session, self.link)
        self.requests = 0

    def ask(self, action: str, text: str | None = None, *, request: str | None = None) -> Intervention:
        self.requests += 1
        body = InterventionCreate(
            action=action, text=text, client_request_id=request or f"req-{self.requests}"
        )
        return service.create_intervention(self.session, self.dana, body)[0]

    def poll(self, after: int = 0) -> CommandBatch:
        response = self.client.get(f"{self.url}/commands?after_ordinal={after}", headers=self.auth)
        assert response.status_code == 200, response.text
        return validate(CommandBatch, response.content)

    def send(self, *events: dict, status: int = 202) -> dict:
        response = post_events(self.client, self.auth, self.execution.id, list(events))
        assert response.status_code == status, response.text
        return response.json()

    @property
    def control(self) -> RunControlSchema:
        return validate(RunControlSchema, self.client.get(f"{self.url}/control").content)

    @property
    def trail(self) -> list[Intervention]:
        return validate(Page[Intervention], self.client.get(f"{self.url}/interventions").content).items


@pytest.fixture
def run(db_client: TestClient, db_session: Session, auth: dict[str, str]) -> Run:
    return Run(db_client, db_session, auth)


def refused(call, *args, **kwargs) -> tuple[int, str]:
    with pytest.raises(ApiError) as raised:
        call(*args, **kwargs)
    return raised.value.status_code, raised.value.code


# Starting a run


def test_a_run_is_controllable_only_when_it_says_so(
    db_client: TestClient, db_session: Session, auth: dict
) -> None:
    agent = make_agent(db_session)
    body = {"agent_id": agent.id, "input": {}, "config": {}}

    def start(**extra: object) -> tuple[str, dict]:
        created = db_client.post("/api/v1/executions", json={**body, **extra}, headers=auth)
        assert created.status_code == 201, created.text
        assert "controllable" not in created.json()  # no v1 response shape changes
        execution_id = created.json()["id"]
        return execution_id, db_client.get(f"/api/v1/executions/{execution_id}/control").json()

    execution_id, control = start(controllable=True)
    assert control == {
        "execution_id": execution_id,
        "controllable": True,
        "state": "running",
        "paused_ms": 0,
        "paused_since": None,
        "held_before": None,
        "sdk_last_poll_at": None,
        "controller": None,
        "control_requests": [],
        "last_intervention_ordinal": 0,
    }
    for ordinary in ({}, {"controllable": False}):
        execution_id, control = start(**ordinary)
        assert (control["controllable"], control["state"]) == (False, None)
        poll = db_client.get(f"/api/v1/executions/{execution_id}/commands", headers=auth)
        assert (poll.status_code, poll.json()["error"]["code"]) == (409, "run_not_controllable")


def test_a_replay_is_never_controllable(db_client: TestClient, db_session: Session, auth: dict) -> None:
    original = make_execution(db_session, make_agent(db_session), status="failed")
    body = {
        "agent_id": original.agent_id,
        "input": {},
        "config": {},
        "replay_of": original.id,
        "controllable": True,
    }
    assert db_client.post("/api/v1/executions", json=body, headers=auth).status_code == 422


def test_unknown_runs_are_404_and_the_poll_needs_the_key(run: Run) -> None:
    missing = "/api/v1/executions/exe_" + "0" * 32
    for path in ("control", "interventions", "commands"):
        assert run.client.get(f"{missing}/{path}", headers=run.auth).status_code == 404
    assert run.client.get(f"{run.url}/commands").status_code == 401
    assert run.control.sdk_last_poll_at is None  # a refused poll is not a sign of life


# What people may ask


def test_the_whole_cycle_is_recorded(run: Run) -> None:
    """Instruct, pause, resume, with the agent's own events confirming each."""
    instruction = run.ask("instruct", "Escalate billing questions.")
    pause = run.ask("pause")
    assert (pause.ordinal, pause.status, pause.delivered_at) == (2, "sent", None)
    assert (pause.control_state_before, pause.control_state_after) == ("running", "pause_requested")
    assert (run.control.state, run.control.last_intervention_ordinal) == ("pause_requested", 2)
    assert (run.control.controller.display_name, run.control.controller.name_verified) == ("Dana", False)

    batch = run.poll()
    assert [(c.ordinal, c.action, c.text, c.intervention_id) for c in batch.commands] == [
        (1, "instruct", "Escalate billing questions.", instruction.id),
        (2, "pause", None, pause.id),
    ]
    assert batch.control_state == "pause_requested"
    assert [row.status for row in run.trail] == ["delivered", "delivered"]
    assert run.control.state == "pause_requested"  # delivered is not done: only the agent's event is

    run.send(
        ev.control(1, "instruction_received", 100, intervention_id=instruction.id),
        ev.control_paused(2, pause.id, 200),
    )
    control = run.control
    assert (control.state, control.paused_ms) == ("paused", 0)
    assert control.paused_since == T0 + timedelta(milliseconds=200)
    assert control.held_before == Checkpoint(step_type="tool_call", name="send_reply")

    resume = run.ask("resume")
    assert (run.control.state, run.control.held_before) == ("resume_requested", None)
    assert [command.intervention_id for command in run.poll(after=2).commands] == [resume.id]
    run.send(
        ev.control(3, "resumed", 5200, intervention_id=resume.id, paused_ms=5000),
        ev.control(4, "instruction_read", 5300, intervention_ids=[instruction.id]),
    )
    control = run.control
    assert (control.state, control.paused_ms, control.paused_since) == ("running", 5000, None)
    assert control.held_before is None

    trail = run.trail
    assert [
        (row.ordinal, row.action, row.status, row.confirmed_by_seq, row.read_by_seq) for row in trail
    ] == [
        (1, "instruct", "confirmed", 1, 4),
        (2, "pause", "confirmed", 2, None),
        (3, "resume", "confirmed", 3, None),
    ]
    assert all(row.delivered_at and row.confirmed_at and row.actor.id == run.dana.id for row in trail)
    # Control events are evidence, not work: no steps, no status change.
    assert (run.execution.status, run.execution.step_count) == ("running", 0)
    assert run.session.scalars(select(Step)).all() == []
    assert run.client.get(f"{run.url}/events").json()["total"] == 4


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize(
    ("action", "allowed_from", "after"),
    [
        ("pause", {"running", "resume_requested", "pause_expired"}, "pause_requested"),
        ("resume", {"pause_requested", "paused", "pause_expired"}, "resume_requested"),
        ("instruct", set(STATES), None),
    ],
)
def test_transitions(run: Run, action: str, allowed_from: set[str], after: str | None, state: str) -> None:
    run.session.get(RunControl, run.execution.id).state = state
    text = "Do it differently." if action == "instruct" else None
    if state in allowed_from:
        row = run.ask(action, text)
        assert (row.control_state_before, row.control_state_after) == (state, after or state)
        assert run.control.state == (after or state)
    else:
        assert refused(run.ask, action, text) == (409, "invalid_control_transition")
        assert (run.control.state, run.trail) == (state, [])


def test_a_hold_longer_than_an_integer_column_counts(run: Run) -> None:
    """25 days, which is above 2^31 ms. It ended before the first step, so it is not a wait for people too."""
    days = 25 * 24 * 3_600_000
    run.execution.started_at = T0 - timedelta(milliseconds=days + 500)
    pause, resume = run.ask("pause"), run.ask("resume")
    run.send(
        ev.control_paused(1, pause.id, -days),
        ev.control(2, "resumed", 0, intervention_id=resume.id, paused_ms=days),
        ev.step_started(3, step := ev.new_step_id(), 100),
        ev.step_completed(4, step, 200),
        ev.execution_completed(5, 300),
    )
    assert run.control.paused_ms == days
    uncounted = load_uncounted_time(run.session, run.execution)
    assert (uncounted.paused_ms, uncounted.wait_ms) == (days, 600)


def test_who_may_ask_and_when(run: Run, db_session: Session) -> None:
    pause = InterventionCreate(action="pause", client_request_id="r")
    viewer = make_participant(db_session, make_share_link(db_session, run.execution), display_name="Sam")
    assert refused(service.create_intervention, db_session, viewer, pause) == (403, "forbidden")

    ordinary = make_execution(db_session, make_agent(db_session))
    stranger = make_participant(db_session, make_share_link(db_session, ordinary, role="controller"))
    assert refused(service.create_intervention, db_session, stranger, pause) == (409, "run_not_controllable")

    run.send(ev.execution_completed(1, 100))
    for action, text in (("pause", None), ("instruct", "Too late.")):
        assert refused(run.ask, action, text) == (409, "execution_already_terminal")
    assert run.trail == []


def test_repeating_a_request_returns_the_original_row(run: Run) -> None:
    body = InterventionCreate(action="pause", client_request_id="once")
    first, created = service.create_intervention(run.session, run.dana, body)
    again, created_again = service.create_intervention(run.session, run.dana, body)
    assert (created, created_again, again.id) == (True, False, first.id)
    run.send(ev.execution_completed(1, 100))
    after_the_end, created = service.create_intervention(run.session, run.dana, body)
    assert (after_the_end.id, after_the_end.status, created) == (first.id, "not_applied", False)
    assert len(run.trail) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"action": "instruct"},
        {"action": "instruct", "text": "   "},
        {"action": "instruct", "text": "x" * 2001},
        {"action": "pause", "text": "please"},
        {"action": "stop"},
        {"action": "pause", "client_request_id": ""},
    ],
)
def test_malformed_requests_are_rejected(body: dict) -> None:
    with pytest.raises(ValidationError):
        InterventionCreate(**{"client_request_id": "r", **body})


def test_the_controller_of_a_revoked_or_expired_link_is_not_the_controller(run: Run) -> None:
    assert run.control.controller.id == run.dana.id
    run.link.expires_at = utcnow() - timedelta(seconds=1)
    assert run.control.controller is None
    run.link.expires_at, run.link.revoked_at = utcnow() + timedelta(hours=1), utcnow()
    assert run.control.controller is None
    assert run.control.controllable is True


# The SDK's poll


def test_a_lost_response_loses_no_command(run: Run) -> None:
    run.ask("pause")
    first = run.poll()
    delivered_at = run.trail[0].delivered_at
    assert run.poll().commands == first.commands  # the same cursor returns them again
    assert run.trail[0].delivered_at == delivered_at  # and the first delivery stands
    assert run.poll(after=1).commands == []
    assert run.client.get(f"{run.url}/commands?after_ordinal=-1", headers=run.auth).status_code == 422


def test_a_poll_after_the_end_does_not_reopen_anything(run: Run) -> None:
    run.ask("pause")
    run.send(ev.execution_completed(1, 100))
    assert len(run.poll().commands) == 1
    (row,) = run.trail
    assert row.status == "not_applied" and row.delivered_at is not None


# What the agent's events confirm


def test_a_resume_that_overtakes_a_pause_cancels_it(run: Run) -> None:
    run.ask("pause")
    resume = run.ask("resume")
    assert resume.control_state_before == "pause_requested"
    run.poll()
    run.send(ev.control(1, "resumed", 100, intervention_id=resume.id, paused_ms=0))
    assert [(row.action, row.status) for row in run.trail] == [
        ("pause", "cancelled"),
        ("resume", "confirmed"),
    ]
    assert run.trail[0].confirmed_at is None
    assert (run.control.state, run.control.paused_ms) == ("running", 0)


@pytest.mark.parametrize("name", ["paused", "pause_expired"])
def test_a_late_event_does_not_hide_a_requested_resume(run: Run, name: str) -> None:
    """The agent's event was on its way when someone pressed resume."""
    pause = run.ask("pause")
    run.send(ev.control_paused(1, pause.id, 100))
    resume = run.ask("resume")
    late = (
        ev.control_paused(2, pause.id, 200)
        if name == "paused"
        else ev.control(2, name, 200, intervention_id=pause.id, reason="max_pause", paused_ms=100)
    )
    run.send(late)
    assert run.control.state == "resume_requested"
    assert refused(run.ask, "resume") == (409, "invalid_control_transition")
    run.send(ev.control(3, "resumed", 300, intervention_id=resume.id, paused_ms=0))
    assert run.control.state == "running"


def test_a_pause_after_an_unconfirmed_resume_is_not_hidden_by_it(run: Run) -> None:
    """Somebody resumed, saw something wrong, and paused again before the agent had answered."""
    first = run.ask("pause")
    run.send(ev.control_paused(1, first.id, 100))
    resume = run.ask("resume")
    second = run.ask("pause")
    assert run.control.state == "pause_requested"
    run.send(ev.control(2, "resumed", 200, intervention_id=resume.id, paused_ms=100))
    assert (run.control.state, run.control.paused_ms) == ("pause_requested", 100)
    run.send(ev.control_paused(3, second.id, 210))
    assert run.control.state == "paused"
    assert [row.status for row in run.trail] == ["confirmed"] * 3


def test_an_expired_pause_can_be_paused_anew(run: Run) -> None:
    first = run.ask("pause")
    expired = {"intervention_id": first.id, "reason": "max_pause", "paused_ms": 900}
    run.send(ev.control_paused(1, first.id, 100), ev.control(2, "pause_expired", 1000, **expired))
    second = run.ask("pause")
    assert (second.control_state_before, second.control_state_after) == ("pause_expired", "pause_requested")
    run.send(ev.control_paused(3, second.id, 1200))
    assert run.control.state == "paused"
    resume = run.ask("resume")
    run.send(ev.control(4, "resumed", 1500, intervention_id=resume.id, paused_ms=300))
    assert (run.control.state, run.control.paused_ms) == ("running", 1200)


def test_an_expired_pause_can_hold_again_and_is_not_cancelled_by_its_resume(run: Run) -> None:
    pause = run.ask("pause")
    run.send(
        ev.control_paused(1, pause.id, 1000),
        ev.control(
            2,
            "pause_expired",
            31_000,
            intervention_id=pause.id,
            reason="ghostwatch_unreachable",
            paused_ms=30_000,
        ),
    )
    assert (run.control.state, run.control.paused_ms, run.control.paused_since) == (
        "pause_expired",
        30_000,
        None,
    )
    run.send(ev.control_paused(3, pause.id, 40_000))  # back in contact, held again
    assert (run.control.state, run.control.paused_since) == ("paused", T0 + timedelta(seconds=40))
    confirmed_at = run.trail[0].confirmed_at

    resume = run.ask("resume")
    run.send(ev.control(4, "resumed", 42_000, intervention_id=resume.id, paused_ms=2000))
    row = run.trail[0]
    assert (row.status, row.confirmed_by_seq, row.confirmed_at) == ("confirmed", 1, confirmed_at)
    assert run.control.paused_ms == 32_000


def test_resending_a_batch_counts_paused_time_once(run: Run) -> None:
    pause, resume = run.ask("pause"), run.ask("resume")
    batch = [
        ev.control_paused(1, pause.id, 100),
        ev.control(2, "resumed", 600, intervention_id=resume.id, paused_ms=500),
    ]
    assert run.send(*batch)["accepted"] == 2
    assert run.send(*batch)["duplicates"] == 2
    assert run.control.paused_ms == 500


def test_events_must_refer_to_this_runs_own_interventions(
    run: Run, db_client: TestClient, db_session: Session, auth: dict
) -> None:
    pause = run.ask("pause")
    other = Run(db_client, db_session, auth)
    theirs = other.ask("pause")
    ordinary = make_execution(db_session, make_agent(db_session))

    def message(response) -> str:
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "validation_error"
        return response.json()["error"]["details"][0]["msg"]

    def post(execution: Execution, *events: dict):
        return post_events(db_client, auth, execution.id, list(events))

    assert "does not belong" in message(post(run.execution, ev.control_paused(1, theirs.id)))
    assert "does not belong" in message(post(run.execution, ev.control_paused(1, "ivn_" + "0" * 32)))
    assert "which is pause" in message(
        post(run.execution, ev.control(1, "resumed", intervention_id=pause.id, paused_ms=0))
    )
    assert "not controllable" in message(post(ordinary, ev.control_paused(1, pause.id)))
    # All or nothing: a good event in the same batch is not stored either.
    mixed = [
        ev.control_paused(1, pause.id),
        ev.control(2, "instruction_read", intervention_ids=[theirs.id]),
    ]
    assert "does not belong" in message(post(run.execution, *mixed))
    assert (run.control.state, run.trail[0].status) == ("pause_requested", "sent")
    assert run.client.get(f"{run.url}/events").json()["total"] == 0
    assert other.trail[0].status == "sent"


def test_the_end_of_a_run_closes_what_was_never_applied(run: Run) -> None:
    read = run.ask("instruct", "Be brief.")
    run.ask("instruct", "Stop.")
    pause = run.ask("pause")
    run.poll()
    run.send(
        ev.control(1, "instruction_received", 10, intervention_id=read.id),
        ev.control_paused(2, pause.id, 1000),
        ev.execution_completed(3, 5000),  # ended by another thread, while this one was still held
    )
    assert [row.status for row in run.trail] == ["confirmed", "not_applied", "confirmed"]
    control = run.control
    assert (control.paused_ms, control.paused_since, control.held_before) == (4000, None, None)
    late = run.send(ev.control_paused(4, pause.id, 6000), status=409)
    assert late["error"]["code"] == "execution_already_terminal"


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("end", [ev.execution_completed, ev.execution_failed])
def test_the_state_stays_what_it_was_when_the_run_ended(run: Run, state: str, end) -> None:
    """So `state` alone never says that a run is live: only the execution's status does."""
    pause = run.ask("pause")
    if state in ("paused", "pause_expired"):
        run.send(ev.control_paused(1, pause.id, 100))
    if state == "pause_expired":
        run.send(ev.control(2, state, 200, intervention_id=pause.id, reason="max_pause", paused_ms=100))
    if state in ("resume_requested", "running"):
        resume = run.ask("resume")
    if state == "running":
        run.send(ev.control(1, "resumed", 100, intervention_id=resume.id, paused_ms=0))
    assert run.control.state == state
    run.send(end(3, 5000))
    for action in ("pause", "resume"):
        assert refused(run.ask, action) == (409, "execution_already_terminal")
    run.poll()
    assert (run.control.state, run.control.paused_since) == (state, None)


# Contract §8 for runs a person stepped into


def baseline(session: Session, count: int = 5, duration_ms: int = 1000) -> Execution:
    agent = make_agent(session)
    for index in range(1, count + 1):
        started_at = T0 - index * timedelta(hours=1)
        last = make_execution(
            session, agent, status="completed", started_at=started_at, duration_ms=duration_ms
        )
    return last


def anomalies(session: Session, execution: Execution) -> dict[str, Anomaly]:
    rows = session.scalars(select(Anomaly).where(Anomaly.execution_id == execution.id))
    return {row.type: row for row in rows}


@pytest.mark.parametrize(("paused_ms", "spike"), [(9000, False), (2000, True)])
def test_paused_time_is_not_the_agents_own(run: Run, paused_ms: int, spike: bool) -> None:
    run.execution.agent_id = baseline(run.session).agent_id  # median 1,000 ms: the rule fires above 3,000
    pause, resume = run.ask("pause"), run.ask("resume")
    run.send(
        ev.control_paused(1, pause.id, 100),
        ev.control(2, "resumed", 100 + paused_ms, intervention_id=resume.id, paused_ms=paused_ms),
        ev.execution_completed(3, 10_000),
    )
    assert run.execution.duration_ms == 10_000  # the run's own duration is untouched
    raised = anomalies(run.session, run.execution)
    assert ("duration_spike" in raised) == spike
    if spike:
        anomaly = raised["duration_spike"]
        assert anomaly.explanation.startswith(
            "Execution took 10,000 ms, of which 2,000 ms were paused and are not counted. Baseline median"
        )
        assert anomaly.title == "Duration 8.0× above baseline"
        assert anomaly.evidence[0]["observed"] == {"duration_ms": 10_000, "paused_ms": 2000, "wait_ms": 0}
        assert anomaly.evidence[0]["expected"] == 3000


def work(seq: int, start_ms: int, end_ms: int) -> list[dict]:
    step_id = ev.new_step_id()
    return [ev.step_started(seq, step_id, start_ms), ev.step_completed(seq + 1, step_id, end_ms)]


@pytest.mark.parametrize(("wait_ms", "spike"), [(9000, False), (7000, False), (6999, True), (2000, True)])
def test_waiting_for_people_to_join_is_not_the_agents_own_time(run: Run, wait_ms: int, spike: bool) -> None:
    run.execution.agent_id = baseline(run.session).agent_id  # median 1,000 ms: the rule fires above 3,000
    run.send(*work(1, wait_ms, 9500), ev.execution_completed(3, 10_000))
    raised = anomalies(run.session, run.execution)
    assert ("duration_spike" in raised) == spike
    if spike:
        anomaly = raised["duration_spike"]
        assert anomaly.rule_id == "duration_spike.v4"
        assert anomaly.explanation.startswith(
            f"Execution took 10,000 ms, of which {wait_ms:,} ms were before its first step and are not counted. "
            "Baseline median"
        )
        assert anomaly.evidence[0]["observed"] == {"duration_ms": 10_000, "paused_ms": 0, "wait_ms": wait_ms}


@pytest.mark.parametrize("end", ["resumed", "pause_expired"])
def test_a_hold_before_the_first_step_is_left_out_only_once(run: Run, end: str) -> None:
    run.execution.agent_id = baseline(run.session).agent_id
    pause, resume = run.ask("pause"), run.ask("resume")
    ending = {"intervention_id": resume.id} if end == "resumed" else {
        "intervention_id": pause.id, "reason": "max_pause"
    }  # fmt: skip
    run.send(
        ev.control_paused(1, pause.id, 500),
        ev.control(2, end, 4500, paused_ms=4000, **ending),
        *work(3, 5000, 9500),  # 5,000 ms after the start, and held for 4,000 of them
        ev.execution_completed(5, 10_000),
    )
    anomaly = anomalies(run.session, run.execution)["duration_spike"]
    assert anomaly.explanation.startswith(
        "Execution took 10,000 ms, of which 4,000 ms were paused and 1,000 ms were before its first step. "
        "Neither is counted. Baseline median"
    )
    assert anomaly.title == "Duration 5.0× above baseline"
    assert anomaly.evidence[0]["observed"] == {"duration_ms": 10_000, "paused_ms": 4000, "wait_ms": 1000}


def test_a_hold_after_the_first_step_does_not_shorten_the_wait(run: Run) -> None:
    run.execution.agent_id = baseline(run.session).agent_id
    pause, resume = run.ask("pause"), run.ask("resume")
    run.send(
        *work(1, 3000, 3100),
        ev.control_paused(3, pause.id, 3100),
        ev.control(4, "resumed", 5100, intervention_id=resume.id, paused_ms=2000),
        *work(5, 5100, 9500),
        ev.execution_completed(7, 10_000),
    )
    anomaly = anomalies(run.session, run.execution)["duration_spike"]
    assert anomaly.evidence[0]["observed"] == {"duration_ms": 10_000, "paused_ms": 2000, "wait_ms": 3000}


def test_a_run_without_a_step_has_no_wait(run: Run) -> None:
    """Nobody can tell what its time was spent on, so all of it counts."""
    run.execution.agent_id = baseline(run.session).agent_id
    run.send(ev.execution_completed(1, 10_000))
    assert anomalies(run.session, run.execution)["duration_spike"].evidence[0]["observed"] == 10_000


def test_the_baseline_leaves_out_the_wait_of_its_runs(run: Run, db_session: Session) -> None:
    """But only of runs that people can join: a slow start of any other run is the agent's own."""
    from app.services.anomaly.baseline import load_baseline

    agent = make_agent(db_session)
    for minutes, make in ((1, make_controllable_execution), (2, make_execution)):
        started_at = T0 - timedelta(minutes=minutes)
        earlier = make(db_session, agent, status="completed", started_at=started_at, duration_ms=50_000)
        for ordinal, seconds in ((1, 40), (2, 45)):
            make_step(db_session, earlier, ordinal, started_at=started_at + timedelta(seconds=seconds))
    run.execution.agent_id = agent.id
    db_session.flush()
    assert load_baseline(db_session, run.execution).durations_ms == [10_000, 50_000]


def test_an_investigation_compares_the_same_time_as_the_rule(run: Run) -> None:
    from app.services.investigation.context import load_context
    from app.services.investigation.facts import build_facts

    run.execution.agent_id = baseline(run.session).agent_id
    pause, resume = run.ask("pause"), run.ask("resume")
    run.send(
        *work(1, 3000, 3100),
        ev.control_paused(3, pause.id, 3100),
        ev.control(4, "resumed", 5100, intervention_id=resume.id, paused_ms=2000),
        *work(5, 5100, 9500),
        ev.execution_completed(7, 10_000),
    )
    facts = build_facts(load_context(run.session, run.execution))
    (fact,) = [fact for fact in facts.facts if fact["id"] == facts.ids["baseline"]]
    assert fact["statement"].startswith(
        "This execution took 10000 ms over 2 steps, or 5000 ms without pauses and the time before its first "
        "step. Over the 5 completed runs of"
    )
    observed = fact["evidence"][0]["observed"]
    assert (observed["duration_ms"], observed["paused_ms"], observed["wait_ms"]) == (10_000, 2000, 3000)


def test_a_run_that_ends_while_held_is_not_a_spike(run: Run) -> None:
    run.execution.agent_id = baseline(run.session).agent_id
    pause = run.ask("pause")
    run.send(ev.control_paused(1, pause.id, 500), ev.execution_completed(2, 60_000))
    assert "duration_spike" not in anomalies(run.session, run.execution)


def test_runs_with_an_intervention_are_left_out_of_the_baseline(run: Run, db_session: Session) -> None:
    """They are skipped before the last 20 are taken, so they do not use up a place either."""
    from app.services.anomaly.baseline import load_baseline

    agent_id = baseline(db_session, count=20).agent_id
    for minutes in range(1, 4):
        touched = make_controllable_execution(
            db_session,
            status="completed",
            started_at=T0 - timedelta(minutes=minutes),
            duration_ms=90_000,
            agent_id=agent_id,
        )
        make_intervention(
            db_session, touched, make_participant(db_session, make_share_link(db_session, touched))
        )
    untouched = make_controllable_execution(
        db_session, status="completed", started_at=T0 - timedelta(minutes=5), duration_ms=1, agent_id=agent_id
    )
    run.execution.agent_id = untouched.agent_id
    db_session.flush()
    loaded = load_baseline(db_session, run.execution)
    assert loaded.durations_ms == [1] + [1000] * 19  # being controllable alone changes nothing


# Staleness: an agent held at a checkpoint has nothing to report, so its SDK's polls count


def quiet(run: Run, *, held: bool, event_ago_s: int, poll_ago_s: int | None) -> Execution:
    control = run.session.get(RunControl, run.execution.id)
    control.state = "paused" if held else "running"
    control.held_since = NOW - timedelta(seconds=event_ago_s) if held else None
    control.sdk_last_poll_at = None if poll_ago_s is None else NOW - timedelta(seconds=poll_ago_s)
    run.execution.last_event_at = NOW - timedelta(seconds=event_ago_s)
    run.session.flush()
    return run.execution


@pytest.mark.parametrize(
    ("held", "event_ago_s", "poll_ago_s", "stale"),
    [
        (True, 599, 1, False),  # paused for ten minutes, and the SDK is still there
        (True, 599, 299, False),
        (True, 599, 300, True),  # the process died while it was paused
        (True, 599, None, True),
        (True, 299, 400, False),  # the later of the two counts
        (False, 599, 1, True),  # not held: a background poll is no proof of progress
    ],
)
def test_staleness_of_a_controllable_run(
    run: Run, held: bool, event_ago_s: int, poll_ago_s: int | None, stale: bool
) -> None:
    execution = quiet(run, held=held, event_ago_s=event_ago_s, poll_ago_s=poll_ago_s)
    assert sweep_stale_executions(run.session, NOW) == int(stale)
    assert execution.status == ("timed_out" if stale else "running")
    assert ("stale_execution" in anomalies(run.session, execution)) == stale


def test_a_paused_run_whose_sdk_went_away_says_so(run: Run) -> None:
    execution = quiet(run, held=True, event_ago_s=600, poll_ago_s=400)
    assert sweep_stale_executions(run.session, NOW) == 1
    anomaly = anomalies(run.session, execution)["stale_execution"]
    assert anomaly.title == "No event or command poll for 400,000 ms; marked timed out"
    assert "The execution was paused and sent no event or command poll for 400,000 ms" in anomaly.explanation
    assert anomaly.evidence[0]["observed"] == {
        "last_event_at": ev.at(0),
        "last_poll_at": ev.at(200_000),
        "idle_ms": 400_000,
    }


def test_a_poll_that_arrives_just_before_the_sweep_wins(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    execution = quiet(run, held=True, event_ago_s=600, poll_ago_s=400)
    real = ingest.time_out_if_stale

    def poll_arrives_first(session: Session, execution_id: str, now: object) -> bool:
        session.get(RunControl, execution_id).sdk_last_poll_at = NOW
        session.flush()
        return real(session, execution_id, now)

    monkeypatch.setattr(ingest, "time_out_if_stale", poll_arrives_first)
    assert sweep_stale_executions(run.session, NOW) == 0
    assert execution.status == "running"


def test_participants_of_one_run_cannot_reach_another(run: Run, db_session: Session) -> None:
    """The run comes from the participant's own link; there is no way to name a different one."""
    other = make_controllable_execution(db_session)
    dana_elsewhere = make_participant(db_session, make_share_link(db_session, other, role="controller"))
    row, _ = service.create_intervention(
        db_session, dana_elsewhere, InterventionCreate(action="pause", client_request_id="r")
    )
    assert row.execution_id == other.id
    assert (run.control.state, run.trail) == ("running", [])
    assert db_session.scalars(select(Participant).where(Participant.id == run.dana.id)).one()


# Investigations


def test_an_investigation_lists_what_people_did(run: Run) -> None:
    overtaken = run.ask("pause")
    first_resume = run.ask("resume")
    run.send(ev.control(1, "resumed", 10, intervention_id=first_resume.id, paused_ms=0))
    pause = run.ask("pause")
    instruct = run.ask("instruct", "Leave ticket 7 out.")
    resume = run.ask("resume")
    late = run.ask("instruct", "Post it in the support channel as well.")
    run.send(
        ev.control_paused(2, pause.id, 20),
        ev.control(3, "instruction_received", 30, intervention_id=instruct.id),
        ev.control(4, "resumed", 40, intervention_id=resume.id, paused_ms=20),
        ev.control(5, "instruction_read", 50, intervention_ids=[instruct.id]),
        *work(6, 60, 70),
        ev.execution_completed(8, 80, output={"tickets": 6}),
    )
    url = f"/api/v1/investigations/{run.execution.id}"
    assert run.client.post(url).status_code == 202
    report = validate(InvestigationSchema, run.client.get(url).content).report

    facts = [fact for fact in report.facts if fact.evidence[0].kind == "intervention"]
    assert facts == report.facts[-6:]
    dana = '"Dana" (name not verified)'
    assert [fact.statement for fact in facts] == [
        f"{dana} asked to pause the run. A later resume cancelled it before it took effect.",
        f"{dana} asked to resume the run. The agent confirmed it.",
        f"{dana} asked to pause the run. The agent confirmed it.",
        f"{dana} sent the agent an instruction. The agent confirmed it and read it.",
        f"{dana} asked to resume the run. The agent confirmed it.",
        f"{dana} sent the agent an instruction. The run ended before the agent confirmed it.",
    ]
    evidence = [
        (fact.evidence[0].ref_id, fact.evidence[0].observed, fact.evidence[0].excerpt) for fact in facts
    ]
    assert evidence == [
        (overtaken.id, "cancelled", None),
        (first_resume.id, "confirmed", None),
        (pause.id, "confirmed", None),
        (instruct.id, "confirmed", "Leave ticket 7 out."),
        (resume.id, "confirmed", None),
        (late.id, "not_applied", "Post it in the support channel as well."),
    ]
    assert (report.root_cause.status, report.hypotheses) == ("no_problem_found", [])
