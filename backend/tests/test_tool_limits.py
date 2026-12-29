"""Calls over a limit that the agent's code declares for a tool (`metadata.limit`, written by the SDK)."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Anomaly, Execution
from app.providers.llm.rule_based import RuleBasedProvider
from app.services.investigation.context import load_context
from app.services.investigation.engine import build_report
from tests.events import (
    execution_completed,
    execution_failed,
    new_step_id,
    post_events,
    step_completed,
    step_failed,
    step_started,
)
from tests.factories import make_agent, make_execution

NOT_RUN = {
    "type": "ToolLimitExceeded",
    "message": "refund was not run: amount is 50000, and its limit is 200",
    "stacktrace": None,
}


def limit(**changes: Any) -> dict[str, Any]:
    values = {
        "kind": "max_value",
        "field": "amount",
        "limit": 200,
        "value": 50_000,
        "mode": "enforce",
        "reason": "over",
    }
    return {**values, **changes}


def refund(seq: int, *, over: Any = None, stopped: bool = False) -> list[dict[str, Any]]:
    step_id = new_step_id()
    metadata = {"side_effects": True} | ({"limit": over} if over is not None else {})
    start = step_started(
        seq,
        step_id,
        name="refund",
        step_type="tool_call",
        tool_name="refund",
        input={"amount": seq},
        metadata=metadata,
    )
    return [
        start,
        step_failed(seq + 1, step_id, 50, error=NOT_RUN) if stopped else step_completed(seq + 1, step_id, 50),
    ]


@pytest.fixture
def run(db_session: Session) -> Execution:
    return make_execution(db_session, make_agent(db_session), status="running")


def anomalies(session: Session) -> list[Anomaly]:
    return list(session.scalars(select(Anomaly)))


def test_a_call_that_a_limit_stopped(
    db_client: TestClient, db_session: Session, auth: dict, run: Execution
) -> None:
    events = [*refund(1, over=limit(), stopped=True), execution_failed(3, 90, error=NOT_RUN)]
    assert post_events(db_client, auth, run.id, events).status_code == 202
    (anomaly,) = anomalies(db_session)
    assert (anomaly.type, anomaly.severity, anomaly.rule_id) == ("tool_limit", "high", "tool_limit.v1")
    assert anomaly.title == "refund was stopped by its limit: amount is 50000, and its limit is 200"
    (evidence,) = anomaly.evidence
    assert (evidence["field"], evidence["observed"], evidence["expected"]) == ("metadata.limit", 50_000, 200)

    report = build_report(load_context(db_session, run), RuleBasedProvider())[0]
    assert "Step 1 refund was not run: amount is 50000, and its limit is 200." in [
        f.statement for f in report.facts
    ]
    assert (
        report.root_cause.status == "insufficient_evidence"
    )  # nothing says why the agent asked for that much


def test_a_call_over_an_observed_limit(
    db_client: TestClient, db_session: Session, auth: dict, run: Execution
) -> None:
    events = [*refund(1), *refund(3, over=limit(mode="observe")), execution_completed(5, 200)]
    post_events(db_client, auth, run.id, events)
    (anomaly,) = anomalies(db_session)
    assert anomaly.title == "refund went over its limit: amount is 50000, and its limit is 200"
    assert "Step 2 refund went over a limit that only observes" in anomaly.explanation


def test_a_call_that_a_pause_blocked_is_not_said_to_have_run(
    db_client: TestClient, db_session: Session, auth: dict, run: Execution
) -> None:
    """The SDK checks the limit first. After that, a pause or a sandbox replay may still keep the call from running."""
    events = [
        *refund(1, over=limit(mode="observe"), stopped=True),
        execution_failed(3, 90, error=NOT_RUN),
    ]
    post_events(db_client, auth, run.id, events)
    (anomaly,) = anomalies(db_session)
    assert " ran" not in anomaly.title + anomaly.explanation + anomaly.evidence[0]["label"]


def test_stopped_calls_are_neither_failures_nor_retries(
    db_client: TestClient, db_session: Session, auth: dict, run: Execution
) -> None:
    events = [event for n in range(12) for event in refund(2 * n + 1, over=limit(), stopped=True)]
    post_events(db_client, auth, run.id, [*events, execution_completed(25, 900)])
    (anomaly,) = anomalies(db_session)
    assert anomaly.type == "tool_limit"
    report = build_report(load_context(db_session, run), RuleBasedProvider())[0]
    assert any("12 calls went over a limit" in gap for gap in report.evidence_gaps)


def test_a_value_that_could_not_be_checked(
    db_client: TestClient, db_session: Session, auth: dict, run: Execution
) -> None:
    over = limit(value="a lot", reason="unreadable")
    post_events(db_client, auth, run.id, [*refund(1, over=over, stopped=True), execution_completed(3, 90)])
    (anomaly,) = anomalies(db_session)
    assert 'amount has to be a number of at most 200, and it is "a lot"' in anomaly.explanation


CALLS = limit(kind="max_calls", field=None, limit=20, value=21)
TOOLS = limit(kind="allowed_tools", field=None, limit=["lookup"], value="refund", reason="not_allowed")


@pytest.mark.parametrize(
    ("over", "title"),
    [
        (CALLS, "refund was stopped by its limit: it is call 21 of this run, and the limit is 20"),
        (
            CALLS | {"mode": "observe"},
            "refund went over its limit: it is call 21 of this run, and the limit is 20",
        ),
        (TOOLS, "refund was not run: it is not one of the agent's allowed tools"),
        (
            TOOLS | {"mode": "observe"},
            "refund was called, although it is not one of the agent's allowed tools",
        ),
    ],
)
def test_the_number_of_calls_and_the_allowed_tools(
    db_client: TestClient, db_session: Session, auth: dict, run: Execution, over: dict[str, Any], title: str
) -> None:
    events = [*refund(1, over=over, stopped=over["mode"] == "enforce"), execution_completed(3, 90)]
    post_events(db_client, auth, run.id, events)
    (anomaly,) = anomalies(db_session)
    assert anomaly.title == title
    assert (anomaly.evidence[0]["observed"], anomaly.evidence[0]["expected"]) == (
        over["value"],
        over["limit"],
    )


@pytest.mark.parametrize(
    "own",
    [
        "none",
        5,
        [],
        {},
        {"kind": "max_value"},
        limit(mode="loud"),
        limit(field=7),
        limit(kind="mine"),
        limit(kind=["max_calls"]),
        CALLS | {"reason": "unreadable"},
    ],
)
def test_metadata_that_only_shares_the_name_is_no_limit(
    db_client: TestClient, db_session: Session, auth: dict, run: Execution, own: Any
) -> None:
    assert (
        post_events(db_client, auth, run.id, [*refund(1, over=own), execution_completed(3, 90)]).status_code
        == 202
    )
    assert anomalies(db_session) == []
