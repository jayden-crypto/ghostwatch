"""Rule run_limit_exceeded, and the rules that compare a run with a limit or a baseline while it still runs."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import ids
from app.models import Agent, Anomaly, Event, Execution
from app.services.anomaly import rules
from app.services.anomaly.baseline import UncountedTime
from app.services.anomaly.engine import STILL_RUNNING, evaluate, evaluate_running
from app.services.anomaly.rules import RuleInput, SoFar
from app.services.anomaly.thresholds import DEFAULT_MAX_STEPS
from tests import events as ev
from tests.events import new_step_id, post_events
from tests.factories import T0, make_agent, make_controllable_execution, make_execution, make_step
from tests.test_anomaly_rules import assert_well_formed, execution
from tests.test_repeated_step import BLOCKED, anomalies

USED = {"step_count": 41, "tokens_input": 900, "tokens_output": 101, "duration_ms": 5001}


@pytest.mark.parametrize(
    ("limits", "title", "field", "observed"),
    [
        ({"max_steps": 40}, "41 steps, limit 40", "step_count", 41),
        ({"max_tokens": 1000}, "1,001 tokens, limit 1,000", "tokens_total", 1001),
        ({"max_duration_ms": 5000}, "5,001 ms, limit 5,000", "duration_ms", 5001),
    ],
)
def test_going_over_a_declared_limit(limits: dict, title: str, field: str, observed: int) -> None:
    draft = rules.run_limit_exceeded(RuleInput(execution(config={"limits": limits}, **USED), []))
    assert_well_formed(draft, "run_limit_exceeded", "high")
    assert draft.title == title
    ((name, limit),) = limits.items()
    assert f"(config.limits.{name} = {limit:,})" in draft.explanation
    assert [(item["field"], item["observed"], item["expected"]) for item in draft.evidence] == [
        (field, observed, limit)
    ]


def test_every_limit_that_was_passed_is_named() -> None:
    limits = {"max_steps": 40, "max_tokens": 5000, "max_duration_ms": 5000}
    draft = rules.run_limit_exceeded(RuleInput(execution(config={"limits": limits}, **USED), []))
    assert [item["field"] for item in draft.evidence] == ["step_count", "duration_ms"]
    assert "went over 2 limits" in draft.explanation


@pytest.mark.parametrize(
    "limits",
    [
        {"max_steps": 41, "max_tokens": 1001, "max_duration_ms": 5001},  # reached, not passed
        {"max_steps": "40"},  # what older runs may have under this key
        {"max_steps": True, "max_tokens": -1},
        ["max_steps"],
        None,
    ],
)
def test_run_limits_non_firing_cases(limits: Any) -> None:
    assert rules.run_limit_exceeded(RuleInput(execution(config={"limits": limits}, **USED), [])) is None


def test_a_run_that_reports_no_tokens_has_no_token_limit() -> None:
    run = execution(config={"limits": {"max_tokens": 1}}, step_count=3)
    assert rules.run_limit_exceeded(RuleInput(run, [])) is None


def test_the_default_ceiling_is_for_runs_that_declare_nothing() -> None:
    draft = rules.run_limit_exceeded(RuleInput(execution(step_count=DEFAULT_MAX_STEPS + 1), []))
    assert_well_formed(draft, "run_limit_exceeded", "medium")
    assert draft.title == "501 steps, limit 500"
    assert "declares no limits of its own" in draft.explanation

    assert rules.run_limit_exceeded(RuleInput(execution(step_count=DEFAULT_MAX_STEPS), [])) is None
    declared = execution(step_count=DEFAULT_MAX_STEPS + 1, config={"limits": {"max_tokens": 9}})
    assert rules.run_limit_exceeded(RuleInput(declared, [])) is None


def test_waiting_for_people_does_not_count_towards_the_time_limit() -> None:
    run = execution(config={"limits": {"max_duration_ms": 5000}}, duration_ms=9000)
    paused = UncountedTime(paused_ms=3000, wait_ms=1000)
    assert rules.run_limit_exceeded(RuleInput(run, [], uncounted=paused)) is None
    draft = rules.run_limit_exceeded(RuleInput(run, [], uncounted=UncountedTime(paused_ms=3000)))
    assert draft.title == "6,000 ms, limit 5,000"
    assert "9,000 ms, of which 3,000 ms were paused and are not counted" in draft.explanation
    assert draft.evidence[0]["observed"] == {"duration_ms": 9000, "paused_ms": 3000, "wait_ms": 0}


def test_a_running_execution_is_judged_by_what_it_has_used_so_far() -> None:
    limits = {"max_tokens": 10, "max_duration_ms": 10}
    run = execution("running", config={"limits": limits})
    draft = rules.run_limit_exceeded(RuleInput(run, [], so_far=SoFar(tokens=11, duration_ms=None)))
    assert [item["field"] for item in draft.evidence] == ["tokens_total"]


# declaring them


def test_limits_are_stored_only_if_the_run_declares_them(
    db_client: TestClient, db_session: Session, auth: dict
) -> None:
    agent = make_agent(db_session)

    def config(sent: dict) -> dict:
        body = {"agent_id": agent.id, "config": sent}
        response = db_client.post("/api/v1/executions", json=body, headers=auth)
        assert response.status_code == 201
        return db_client.get(f"/api/v1/executions/{response.json()['id']}").json()["config"]

    assert config({"limits": {"max_steps": 40}})["limits"] == {"max_steps": 40}
    assert "limits" not in config({"limits": None})
    assert "limits" not in config({})


@pytest.mark.parametrize("limits", [{"max_steps": 0}, {"max_tokens": -1}, {"max_step": 40}, 40])
def test_a_limit_that_would_not_work_is_refused(
    db_client: TestClient, db_session: Session, auth: dict, limits: Any
) -> None:
    """A typing error must not silently turn the limit off."""
    body = {"agent_id": make_agent(db_session).id, "config": {"limits": limits}}
    response = db_client.post("/api/v1/executions", json=body, headers=auth)
    assert (response.status_code, response.json()["error"]["code"]) == (422, "validation_error")


# while the execution is running


def add_event(session: Session, run: Execution, seq: int, timestamp: datetime) -> None:
    """A log line, as an agent sends it while a step is going on."""
    values = {"id": ids.new_id(ids.EVENT), "type": "log", "payload": {}, "received_at": timestamp}
    session.add(Event(execution_id=run.id, seq=seq, timestamp=timestamp, **values))
    session.flush()


def earlier_run(session: Session, agent: Agent, index: int, **overrides: Any) -> Execution:
    values = {
        "status": "completed",
        "started_at": T0 - timedelta(hours=index),
        "duration_ms": 1000,
        "tokens_input": 100,
        "tokens_output": 0,
        "step_count": 2,
    }
    run = make_execution(session, agent, **{**values, **overrides})
    make_step(session, run, 1, name="kb", tool_name="kb")
    return run


@pytest.fixture
def agent(db_session: Session) -> Agent:
    """Five ordinary runs: 1 s, 100 tokens, 2 steps, one tool."""
    agent = make_agent(db_session)
    for index in range(1, 6):
        earlier_run(db_session, agent, index)
    return agent


def raised(session: Session, run: Execution) -> dict[str, str]:
    return {anomaly.type: anomaly.severity for anomaly in evaluate_running(session, run.id)}


def test_spikes_are_flagged_while_the_run_goes_on(db_session: Session, agent: Agent) -> None:
    run = make_execution(db_session, agent, step_count=5)
    make_step(db_session, run, 1, type="llm_call", tokens_input=100, tokens_output=100)
    make_step(db_session, run, 2, type="llm_call", tokens_input=250, tokens_output=0)
    make_step(db_session, run, 3, type="llm_call", status="running")
    make_step(db_session, run, 4, name="wipe", tool_name="wipe", status="running")
    add_event(db_session, run, 1, T0 + timedelta(seconds=1))
    add_event(db_session, run, 2, T0 + timedelta(seconds=6))
    created = {anomaly.type: anomaly for anomaly in evaluate_running(db_session, run.id)}
    assert {name: anomaly.severity for name, anomaly in created.items()} == {
        "duration_spike": "high",
        "token_spike": "high",
        "unexpected_pattern": "low",
    }
    assert created["duration_spike"].evidence[0]["observed"] == 6000
    assert created["token_spike"].evidence[0]["observed"] == 450
    assert created["unexpected_pattern"].title == "New tool in this run: wipe"
    assert all(anomaly.explanation.endswith(STILL_RUNNING) for anomaly in created.values())


def test_events_that_arrive_late_do_not_make_a_run_look_slow(db_session: Session, agent: Agent) -> None:
    """After an outage the agent's events come in long after they happened."""
    run = make_execution(db_session, agent, created_at=T0 - timedelta(hours=1))
    add_event(db_session, run, 1, T0 + timedelta(milliseconds=900))
    assert raised(db_session, run) == {}


def test_how_long_a_controllable_run_took_is_judged_at_its_end(db_session: Session, agent: Agent) -> None:
    config = {"limits": {"max_duration_ms": 2000}}
    run = make_controllable_execution(db_session, agent, config=config)
    make_step(db_session, run, 1)
    add_event(db_session, run, 1, T0 + timedelta(minutes=5))
    assert raised(db_session, run) == {}  # it may have been paused all that time

    run.status, run.duration_ms = "completed", 300_000
    assert {anomaly.type for anomaly in evaluate(db_session, run)} == {
        "duration_spike",
        "run_limit_exceeded",
    }


def test_an_agent_that_keeps_trying_a_blocked_tool_hits_its_step_limit(db_session: Session) -> None:
    """The other rules leave blocked calls out, so this is what catches it."""
    agent = make_agent(db_session)
    run = make_controllable_execution(db_session, agent, step_count=12, config={"limits": {"max_steps": 11}})
    for ordinal in range(1, 13):
        make_step(
            db_session, run, ordinal, name="refund", tool_name="refund", type="tool_call",
            input={"amount": 20}, status="failed", error=BLOCKED,
        )  # fmt: skip
    assert raised(db_session, run) == {"run_limit_exceeded": "high"}


def finish(client: TestClient, auth: dict, run: Execution, duration_ms: int) -> None:
    assert post_events(client, auth, run.id, [ev.execution_completed(90, duration_ms)]).status_code == 202


def test_a_flag_outlives_a_change_of_the_baseline(
    db_client: TestClient, db_session: Session, auth: dict, agent: Agent
) -> None:
    """Slower runs that started earlier end in the meantime. What was raised was true, and stays."""
    slow = [
        earlier_run(db_session, agent, 0, status="running", duration_ms=None, started_at=T0) for _ in range(9)
    ]
    run = make_execution(db_session, agent, started_at=T0 + timedelta(milliseconds=1), step_count=1)
    add_event(db_session, run, 1, run.started_at + timedelta(milliseconds=5500))
    assert raised(db_session, run) == {"duration_spike": "high"}
    before = anomalies(db_session, run)["duration_spike"]
    was = (before.title, before.explanation, before.evidence)

    for other in slow:
        other.status, other.duration_ms = "completed", 9000
    make_step(db_session, run, 1, name="kb", tool_name="kb")
    db_session.flush()
    finish(db_client, auth, run, 6000)

    (after,) = anomalies(db_session, run).values()
    assert (after.title, after.explanation, after.evidence) == was
    assert "median for" in after.explanation and "1,000 ms over 5 runs" in after.explanation


def test_a_flag_never_gets_weaker(db_session: Session, agent: Agent) -> None:
    run = make_execution(db_session, agent, step_count=1)
    add_event(db_session, run, 1, T0 + timedelta(milliseconds=5500))
    assert raised(db_session, run) == {"duration_spike": "high"}
    for index in range(6, 14):  # the baseline is slower now: 5.5 s would only be medium
        earlier_run(db_session, agent, 0, duration_ms=1500, started_at=T0 - timedelta(minutes=index))
    make_step(db_session, run, 1, name="kb", tool_name="kb")
    run.status, run.duration_ms = "completed", 5600
    assert evaluate(db_session, run) == []
    anomaly: Anomaly = anomalies(db_session, run)["duration_spike"]
    assert (anomaly.severity, anomaly.evidence[0]["observed"]) == ("high", 5500)


def test_tokens_that_nobody_reported_stay_unknown(
    db_client: TestClient, db_session: Session, auth: dict, agent: Agent
) -> None:
    run = make_execution(db_session, agent, config={"limits": {"max_tokens": 1}})
    step = new_step_id()
    post_events(db_client, auth, run.id, [ev.step_started(1, step), ev.step_completed(2, step, 10)])
    assert raised(db_session, run) == {}
