"""Runs that were flagged don't become normal by themselves. A person can say that they are: `expected`."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Agent, Execution
from app.services.anomaly.baseline import load_baseline
from app.services.anomaly.engine import evaluate, evaluate_running
from tests.factories import (
    T0,
    make_agent,
    make_anomaly,
    make_controllable_execution,
    make_execution,
    make_intervention,
    make_participant,
    make_share_link,
    make_step,
)
from tests.test_anomaly_engine import anomalies_of, seed_baseline

MINUTE = timedelta(minutes=1)
READ_ONLY = {"side_effects": False}


@pytest.fixture
def agent(db_session: Session) -> Agent:
    """20 ordinary runs: 1,000 ms, 1,000 tokens, one web_search call."""
    agent = make_agent(db_session)
    seed_baseline(db_session, agent)
    return agent


def later_run(session: Session, agent: Agent, minutes: int, *tools: str, **values: Any) -> Execution:
    """A completed run after T0 that calls web_search and then these tools."""
    defaults = {"status": "completed", "duration_ms": 1000, "tokens_input": 1000, "tokens_output": 0}
    run = make_execution(session, agent, started_at=T0 + minutes * MINUTE, **{**defaults, **values})
    make_step(session, run, 1, name="web_search", type="tool_call", tool_name="web_search")
    for ordinal, tool in enumerate(tools, start=2):
        make_step(session, run, ordinal, name=tool, type="tool_call", tool_name=tool)
    return run


def found(session: Session, run: Execution) -> dict[str, str]:
    """Evaluate a run that has ended: the types it raises, with their severity."""
    return {anomaly.type: anomaly.severity for anomaly in evaluate(session, run)}


def mark(session: Session, run: Execution, type_: str, status: str = "expected") -> None:
    anomalies_of(session, run.id)[type_].status = status
    session.flush()


# what the baseline leaves out


def test_a_streak_of_flagged_runs_does_not_become_the_baseline(db_session: Session, agent: Agent) -> None:
    """More of them than would leave enough of the last 20, if they were only taken out of those."""
    for minutes in range(1, 18):
        slow = later_run(db_session, agent, minutes, duration_ms=4000)
        assert found(db_session, slow) == {"duration_spike": "medium"}, minutes
    baseline = load_baseline(db_session, later_run(db_session, agent, 30))
    assert (baseline.runs, baseline.duration_median) == (20, 1000)


def test_a_run_counts_again_once_everything_severe_about_it_is_expected(
    db_session: Session, agent: Agent
) -> None:
    odd = later_run(db_session, agent, 1, duration_ms=4000)
    spike = make_anomaly(db_session, odd, type="duration_spike", severity="medium")
    ghost = make_anomaly(db_session, odd, type="ghost_completion", severity="critical")
    current = later_run(db_session, agent, 2)

    def is_counted() -> bool:
        db_session.flush()
        return 4000 in load_baseline(db_session, current).durations_ms

    assert not is_counted()
    spike.status = "expected"
    assert not is_counted()
    ghost.status = "resolved"  # it was wrong, even if it is mended
    assert not is_counted()
    ghost.status = "expected"
    assert is_counted()


def test_a_low_anomaly_keeps_no_run_out(db_session: Session, agent: Agent) -> None:
    run = later_run(db_session, agent, 1, duration_ms=1234)
    make_anomaly(db_session, run, type="unexpected_pattern", severity="low")
    assert 1234 in load_baseline(db_session, later_run(db_session, agent, 2)).durations_ms


# spikes


@pytest.mark.parametrize(
    ("type_", "field", "unit"),
    [("duration_spike", "duration_ms", "ms"), ("token_spike", "tokens_input", "tokens")],
)
def test_an_expected_spike_raises_the_threshold(
    db_session: Session, agent: Agent, type_: str, field: str, unit: str
) -> None:
    first = later_run(db_session, agent, 1, **{field: 9000})
    assert found(db_session, first) == {type_: "high"}
    anomalies_of(db_session, first.id)[type_].evidence = [{"observed": 5500}]  # raised while it was running
    assert found(db_session, later_run(db_session, agent, 2, **{field: 9000})) == {type_: "high"}

    mark(db_session, first, type_)
    assert found(db_session, later_run(db_session, agent, 3, **{field: 13_500})) == {}
    above = later_run(db_session, agent, 4, **{field: 13_501})
    # The run before this one was not flagged, so it is part of the baseline, but nobody has accepted it.
    assert found(db_session, above) == {type_: "high"}
    explanation = anomalies_of(db_session, above.id)[type_].explanation
    assert f"1.5× the 9,000 {unit} marked as expected) = 13,500 {unit}" in explanation


def test_the_threshold_returns_when_the_expected_run_has_left_the_baseline(
    db_session: Session, agent: Agent
) -> None:
    accepted = later_run(db_session, agent, 1, duration_ms=9000)
    found(db_session, accepted)
    mark(db_session, accepted, "duration_spike")
    for minutes in range(2, 22):
        later_run(db_session, agent, minutes)
    assert found(db_session, later_run(db_session, agent, 30, duration_ms=9000)) == {"duration_spike": "high"}


# tools


def test_a_new_tool_with_side_effects_stays_flagged_until_it_is_expected(
    db_session: Session, agent: Agent
) -> None:
    for minutes in (1, 2, 3):
        run = later_run(db_session, agent, minutes, "wipe")
        assert found(db_session, run) == {"unexpected_pattern": "high"}, minutes
    anomaly = anomalies_of(db_session, run.id)["unexpected_pattern"]
    assert anomaly.title == "New tool in this run: wipe"
    assert "Mark this as expected if the agent is meant to use it." in anomaly.explanation

    mark(db_session, run, "unexpected_pattern")
    for minutes in range(4, 30):  # it leaves the last 20 runs, and stays known
        later_run(db_session, agent, minutes)
    assert found(db_session, later_run(db_session, agent, 40, "wipe")) == {}


def test_a_new_tool_that_only_reads_is_a_low_flag_once(db_session: Session, agent: Agent) -> None:
    for minutes, expected in ((1, {"unexpected_pattern": "low"}), (2, {})):
        run = later_run(db_session, agent, minutes)
        make_step(db_session, run, 2, name="kb", type="tool_call", tool_name="kb", metadata_=READ_ONLY)
        assert found(db_session, run) == expected


def test_a_tool_that_is_rarely_needed_is_not_alarming(db_session: Session, agent: Agent) -> None:
    make_step(
        db_session,
        make_execution(
            db_session, agent, status="completed", started_at=T0 - timedelta(days=9), duration_ms=1000
        ),
        1, name="escalate", type="tool_call", tool_name="escalate",
    )  # fmt: skip
    run = later_run(db_session, agent, 1, "escalate", "wipe")
    make_step(db_session, run, 4, name="escalate", type="tool_call", tool_name="escalate")
    assert found(db_session, run) == {"unexpected_pattern": "high"}
    anomaly = anomalies_of(db_session, run.id)["unexpected_pattern"]
    assert anomaly.title == "New tool in this run: wipe"
    assert "no earlier normal run used wipe, and" in anomaly.explanation
    assert found(db_session, later_run(db_session, agent, 2, "escalate")) == {"unexpected_pattern": "low"}


def test_a_tool_from_a_run_that_someone_steered_is_still_new(db_session: Session, agent: Agent) -> None:
    steered = make_controllable_execution(
        db_session, agent, status="completed", started_at=T0 - 5 * MINUTE, duration_ms=1000
    )
    make_intervention(db_session, steered, make_participant(db_session, make_share_link(db_session, steered)))
    make_step(db_session, steered, 1, name="wipe", type="tool_call", tool_name="wipe")
    assert found(db_session, later_run(db_session, agent, 1, "wipe")) == {"unexpected_pattern": "high"}


def test_a_flag_rises_while_the_run_goes_on_and_is_open_again(db_session: Session, agent: Agent) -> None:
    run = later_run(db_session, agent, 1, status="running", duration_ms=None, tokens_input=None)
    make_step(db_session, run, 2, name="kb", type="tool_call", tool_name="kb", metadata_=READ_ONLY)
    (low,) = evaluate_running(db_session, run.id)
    assert (low.type, low.severity) == ("unexpected_pattern", "low")
    mark(db_session, run, "unexpected_pattern", "acknowledged")
    assert evaluate_running(db_session, run.id) == []
    assert low.status == "acknowledged"  # nothing has changed

    make_step(db_session, run, 3, name="wipe", type="tool_call", tool_name="wipe", status="running")
    assert evaluate_running(db_session, run.id) == []  # not a new anomaly, but a worse one
    db_session.refresh(low)
    assert (low.severity, low.status, low.title) == ("high", "open", "New tool in this run: wipe")


# marking


def test_marking_an_anomaly_as_expected(
    db_client: TestClient, db_session: Session, auth: dict, agent: Agent
) -> None:
    run = later_run(db_session, agent, 1, "wipe", status="running", duration_ms=None, tokens_input=None)
    (anomaly,) = evaluate_running(db_session, run.id)
    path = f"/api/v1/anomalies/{anomaly.id}"
    refused = db_client.patch(path, json={"status": "expected"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "conflict")
    assert db_client.patch(path, json={"status": "acknowledged"}).status_code == 200

    run.status = "completed"
    db_session.flush()
    marked = db_client.patch(path, json={"status": "expected"})
    assert (marked.status_code, marked.json()["status"]) == (200, "expected")
    listed = db_client.get("/api/v1/anomalies?status=expected").json()
    assert [item["id"] for item in listed["items"]] == [anomaly.id]
    stats = db_client.get(f"/api/v1/agents/{agent.id}").json()["stats"]
    assert stats["open_anomalies"] == 0
