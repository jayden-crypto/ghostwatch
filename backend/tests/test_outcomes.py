"""What a tool reported, compared with what its check saw afterwards (`outcome.checked`)."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Anomaly, Execution, Investigation
from app.providers.llm.rule_based import RuleBasedProvider
from app.services import ingest
from app.services.investigation.context import load_context
from app.services.investigation.engine import build_report
from app.services.outcomes import same_value
from tests.events import (
    _event,
    execution_completed,
    execution_failed,
    new_step_id,
    step_completed,
    step_failed,
    step_started,
)
from tests.factories import T0, make_agent, make_execution

DECLINED = {"type": "PaymentError", "message": "timed out", "stacktrace": None}


def checked(seq: int, step_id: str, answer: str = "seen", **payload: Any) -> dict[str, Any]:
    values = {
        "seen": {"expected": 45, "observed": 45},
        "nothing": {"expected": 45},
        "no_answer": {"reason": "timeout"},
    }
    return _event(
        seq,
        "outcome.checked",
        500,
        {"step_id": step_id, "check": "refund_is_booked", "answer": answer, **values[answer], **payload},
    )


@pytest.fixture
def run(db_session: Session) -> Execution:
    return make_execution(db_session, make_agent(db_session), status="running")


@pytest.fixture
def send(db_client: TestClient, auth: dict, run: Execution) -> Any:
    def send(*events: dict[str, Any]) -> Any:
        return db_client.post(
            f"/api/v1/executions/{run.id}/events", json={"events": list(events)}, headers=auth
        )

    return send


def refund(seq: int, step_id: str, *, fails: bool = False) -> list[dict[str, Any]]:
    start = step_started(seq, step_id, name="issue_refund", step_type="tool_call", tool_name="issue_refund")
    end = (
        step_failed(seq + 1, step_id, 100, error=DECLINED) if fails else step_completed(seq + 1, step_id, 100)
    )
    return [start, end]


@pytest.mark.parametrize(
    ("fails", "check", "result"),
    [
        (False, {"answer": "seen"}, "match"),
        (False, {"answer": "seen", "expected": 45, "observed": 45.0}, "match"),
        (False, {"answer": "seen", "observed": 90}, "mismatch"),
        (False, {"answer": "nothing"}, "mismatch"),
        (True, {"answer": "nothing"}, "match"),
        (True, {"answer": "seen"}, "mismatch"),
        (True, {"answer": "seen", "observed": 0}, "match"),  # the sum of no refunds
        (True, {"answer": "seen", "observed": 0.1 + 0.2 - 0.3}, "match"),  # booked and taken back again
        (True, {"answer": "seen", "expected": 0.1 + 0.2 - 0.3, "observed": 0}, "mismatch"),
        (True, {"answer": "seen", "expected": 1.5, "observed": 10**400}, "mismatch"),
        (False, {"answer": "seen", "expected": 1.5, "observed": 10**400}, "mismatch"),
        (True, {"answer": "seen", "expected": True, "observed": False}, "match"),
        (True, {"answer": "seen", "expected": [45], "observed": []}, "match"),
        (True, {"answer": "seen", "expected": 0, "observed": 0}, "mismatch"),  # set to 0, although it failed
        (False, {"answer": "seen", "expected": 0, "observed": 0}, "match"),
        (False, {"answer": "seen", "observed": 0}, "mismatch"),
        (False, {"answer": "no_answer"}, "unknown"),
        (True, {"answer": "no_answer", "reason": "error", "error": DECLINED}, "unknown"),
        (False, {"answer": "seen", "expected": "x" * 70_000, "observed": "x" * 70_000}, "unknown"),
        (True, {"answer": "seen", "expected": 45, "observed": "x" * 70_000}, "mismatch"),
    ],
)
def test_the_result_says_whether_the_check_saw_what_the_tool_reported(
    db_client: TestClient,
    db_session: Session,
    run: Execution,
    send: Any,
    fails: bool,
    check: dict,
    result: str,
) -> None:
    step = new_step_id()
    response = send(*refund(1, step, fails=fails), checked(3, step, **check), execution_completed(4, 600))
    assert response.status_code == 202, response.text

    trace = db_client.get(f"/api/v1/executions/{run.id}/trace").json()
    outcome = trace["steps"][0]["outcome"]
    assert (outcome["check"], outcome["result"]) == ("refund_is_booked", result)
    assert outcome["checked_at"].endswith("Z")
    raised = db_session.scalars(select(Anomaly).where(Anomaly.type == "outcome_mismatch")).all()
    assert [anomaly.severity for anomaly in raised] == (["critical"] if result == "mismatch" else [])
    assert trace["execution"]["status"] == "completed"


def test_values_are_too_large_to_compare(db_client: TestClient, run: Execution, send: Any) -> None:
    step = new_step_id()
    send(*refund(1, step), checked(3, step, expected="x" * 70_000, observed="y"), execution_completed(4))
    (stored,) = db_client.get(f"/api/v1/executions/{run.id}/trace").json()["steps"]
    assert (stored["outcome"]["result"], stored["outcome"]["reason"]) == ("unknown", "too_large")


def test_a_step_without_a_check_has_no_outcome(db_client: TestClient, run: Execution, send: Any) -> None:
    send(*refund(1, new_step_id()), execution_completed(3))
    (step,) = db_client.get(f"/api/v1/executions/{run.id}/trace").json()["steps"]
    assert step["outcome"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"answer": "seen", "observed": None},
        {"answer": "seen", "expected": None},
        {"answer": "nothing", "observed": 45},
        {"answer": "no_answer", "reason": None},
        {"answer": "no_answer", "error": DECLINED},  # a timeout has no error
        {"answer": "seen", "reason": "timeout"},
    ],
)
def test_an_answer_that_contradicts_itself_is_refused(send: Any, payload: dict) -> None:
    step = new_step_id()
    assert send(*refund(1, step), checked(3, step, **payload)).status_code == 422


def test_only_a_step_that_has_ended_can_be_checked_and_only_once(send: Any) -> None:
    step = new_step_id()
    start, end = refund(1, step)
    for events in (
        [checked(1, step)],
        [start, checked(2, step)],
        [start, end, checked(3, step), checked(4, step)],
    ):
        response = send(*events)
        assert response.status_code == 422
        assert response.json()["error"]["details"][0]["loc"][-1] == "step_id"
    assert send(start, end, checked(3, step)).json()["accepted"] == 3


def test_the_report_says_what_the_check_saw(db_session: Session, run: Execution, send: Any) -> None:
    lost, twice, unclear = new_step_id(), new_step_id(), new_step_id()
    send(
        *refund(1, lost),
        *refund(3, twice, fails=True),
        *refund(5, unclear),
        checked(7, lost, "nothing", expected=189.0),
        checked(8, twice, observed=45),
        checked(9, unclear, "no_answer", reason="error", error=DECLINED),
        execution_completed(10, 700),
    )
    (anomaly,) = db_session.scalars(select(Anomaly)).all()
    assert (anomaly.type, anomaly.rule_id) == ("outcome_mismatch", "outcome_mismatch.v1")
    assert [(item["ref_id"], item["observed"], item["expected"]) for item in anomaly.evidence] == [
        (lost, None, 189.0),
        (twice, 45, None),
    ]
    (investigation,) = db_session.scalars(select(Investigation)).all()
    assert investigation.trigger == "auto_anomaly"

    report = build_report(load_context(db_session, run), RuleBasedProvider())[0]
    assert (report.root_cause.status, report.root_cause.signature) == ("confirmed", "outcome_mismatch")
    facts = " ".join(fact.statement for fact in report.facts)
    assert "reported success, but the check refund_is_booked found nothing (expected: 189.0)" in facts
    assert "reported a failure, but the check refund_is_booked found: 45" in facts
    assert "gave no answer: it failed with PaymentError: timed out" in facts


def test_an_error_explains_a_failed_run_before_a_mismatch_does(
    db_session: Session, run: Execution, send: Any
) -> None:
    first, second = new_step_id(), new_step_id()
    send(
        *refund(1, first, fails=True),
        step_started(
            3, second, 200, name="issue_refund", step_type="tool_call", tool_name="issue_refund", attempt=2
        ),
        step_failed(4, second, 300, error=DECLINED),
        checked(5, second),
        execution_failed(6, 700, error=DECLINED),
    )
    report = build_report(load_context(db_session, run), RuleBasedProvider())[0]
    assert report.root_cause.signature == "retry_exhaustion"
    assert any("could do it twice" in recommendation.action for recommendation in report.recommendations)
    assert any("but the check refund_is_booked found: 45" in h.statement for h in report.hypotheses)


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        (0.1 + 0.2, 0.3, True),
        (1, 1.0, True),
        (10_000_000.00, 10_000_000.01, False),
        (10**20, 10**20 + 1, False),
        (0.1 + 0.2 - 0.3, 0, True),
        (0.00000001, 0, False),  # one hundred-millionth of a coin is a value
        (0.01, 0, False),
        (10**400, 1.5, False),
        (10**400, 1e308, False),
        (10**400, 10**400, True),
        (1, True, False),
        ("45", 45, False),
        ({"total": 45, "lines": [1.0, 2]}, {"lines": [1, 2.0], "total": 45.0}, True),
        ([1, 2], [2, 1], False),
        ([1], [1, 1], False),
        ({"a": None}, {}, False),
    ],
)
def test_same_value(a: Any, b: Any, same: bool) -> None:
    assert same_value(a, b) is same and same_value(b, a) is same


def test_a_check_that_comes_after_a_timeout_is_told_but_leaves_the_run_as_it_ended(
    db_session: Session, run: Execution, send: Any
) -> None:
    step = new_step_id()
    start, end = refund(1, step)
    send(start)
    now = T0 + timedelta(minutes=10)
    run.last_event_at = now - timedelta(minutes=6)
    db_session.flush()
    assert ingest.time_out_if_stale(db_session, run.id, now) is True

    # The SDK doesn't know of the timeout, so it goes on with its own numbers.
    assert send(end, checked(3, step, observed=90), execution_completed(4, 700)).status_code == 202
    db_session.refresh(run)
    assert run.status == "timed_out"
    raised = db_session.scalars(select(Anomaly.type).where(Anomaly.execution_id == run.id)).all()
    assert "outcome_mismatch" not in raised
    report = build_report(load_context(db_session, run), RuleBasedProvider())[0]
    assert any("but the check refund_is_booked found: 90" in fact.statement for fact in report.facts)


def test_sending_a_check_again_is_a_duplicate_and_does_not_cost_the_end_of_the_run(
    run: Execution, send: Any
) -> None:
    step = new_step_id()
    events = [*refund(1, step), checked(3, step)]
    assert send(*events).json()["accepted"] == 3
    answer = send(
        *events, execution_completed(4, 600)
    ).json()  # the first answer got lost, so all are sent again
    assert (answer["accepted"], answer["duplicates"], answer["execution_status"]) == (1, 3, "completed")
