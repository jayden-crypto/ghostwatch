"""`GET /agents/{id}/backtest`: what a limit would have done to the agent's stored runs."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Agent, Execution
from tests.factories import T0, make_agent, make_anomaly, make_execution, make_step


@pytest.fixture
def agent(db_session: Session) -> Agent:
    return make_agent(db_session)


def run_with(
    session: Session, agent: Agent, *inputs: Any, tool: str = "refund", **overrides: Any
) -> Execution:
    execution = make_execution(session, agent, **{"status": "completed", **overrides})
    for ordinal, value in enumerate(inputs, 1):
        make_step(session, execution, ordinal, name=tool, type="tool_call", tool_name=tool, input=value)
    return execution


def backtest(client: TestClient, agent: Agent, limit: Any = 200, **params: Any) -> dict[str, Any]:
    query = {"tool_name": "refund", "field": "amount", "max_value": limit, **params}
    response = client.get(f"/api/v1/agents/{agent.id}/backtest", params=query)
    assert response.status_code == 200, response.text
    return response.json()


def test_good_runs_and_the_others(db_client: TestClient, db_session: Session, agent: Agent) -> None:
    run_with(db_session, agent, {"amount": 50}, {"amount": 200})
    false_alarm = run_with(
        db_session, agent, {"amount": 201}, {"amount": 5}, started_at=T0 + timedelta(hours=1)
    )
    failed = run_with(db_session, agent, {"amount": 50_000}, {"amount": 900}, status="failed")
    flagged = run_with(db_session, agent, {"amount": 10})
    make_anomaly(db_session, flagged, severity="medium")
    run_with(db_session, agent, {"amount": 999}, tool="charge")

    result = backtest(db_client, agent)
    assert result["good"] == {
        "runs": 2, "calls": 4, "blocked": 1, "not_checked": 0, "runs_blocked": 1, "highest": 201,
    }  # fmt: skip
    assert result["other"] == {
        "runs": 2, "calls": 3, "blocked": 2, "not_checked": 0, "runs_blocked": 1, "highest": 50_000,
    }  # fmt: skip
    assert [(run["execution_id"], run["good"], run["blocked"], run["highest"]) for run in result["runs"]] == [
        (false_alarm.id, True, 1, 201),
        (failed.id, False, 2, 50_000),
    ]


@pytest.mark.parametrize(
    ("severity", "status", "good"),
    [
        ("low", "open", True),
        ("critical", "expected", True),
        ("high", "resolved", False),
        ("medium", "open", False),
    ],
)
def test_a_run_is_good_as_it_is_for_the_baseline(
    db_client: TestClient, db_session: Session, agent: Agent, severity: str, status: str, good: bool
) -> None:
    make_anomaly(db_session, run_with(db_session, agent, {"amount": 1}), severity=severity, status=status)
    result = backtest(db_client, agent)
    assert (result["good"]["runs"], result["other"]["runs"]) == ((1, 0) if good else (0, 1))


def test_a_limit_does_not_look_harmless_because_it_flagged_so_much(
    db_client: TestClient, db_session: Session, agent: Agent
) -> None:
    """It has been observing, and every run over it has the anomaly `tool_limit`. Those may well be good runs."""
    make_anomaly(db_session, run_with(db_session, agent, {"amount": 150}), type="tool_limit", severity="high")
    worse = run_with(db_session, agent, {"amount": 150})
    make_anomaly(db_session, worse, type="tool_limit", severity="high")
    make_anomaly(db_session, worse, type="outcome_mismatch", severity="critical")
    result = backtest(db_client, agent, 100)
    assert (result["good"]["blocked"], result["other"]["blocked"]) == (1, 1)


@pytest.mark.parametrize(
    ("value", "blocked", "not_checked"),
    [
        ({"amount": None}, 1, 0),
        ({"amount": True}, 1, 0),
        ({"amount": [1]}, 1, 0),
        ({"amount": {"value": 1}}, 1, 0),
        ({"amount": "50"}, 0, 1),  # it may have been a Decimal
        ({"amount": 200.0}, 0, 0),
        ({"amount": 200.01}, 1, 0),
        ({"amount": -5}, 0, 0),
        ({"order": "A"}, 0, 1),
        ({"_truncated": True, "original_bytes": 70_000, "preview": '{"amount": 5'}, 0, 1),
        ("50", 0, 1),
        ([50], 0, 1),
        (None, 0, 1),
    ],
)
def test_values_that_are_no_plain_number(
    db_client: TestClient, db_session: Session, agent: Agent, value: Any, blocked: int, not_checked: int
) -> None:
    run_with(db_session, agent, value)
    good = backtest(db_client, agent)["good"]
    assert (good["calls"], good["blocked"], good["not_checked"]) == (1, blocked, not_checked)


def test_what_is_left_out(db_client: TestClient, db_session: Session, agent: Agent) -> None:
    original = run_with(db_session, agent, {"amount": 1})
    run_with(db_session, agent, {"amount": 999}, replay_of=original.id)
    run_with(db_session, agent, {"amount": 999}, status="running")
    run_with(db_session, make_agent(db_session), {"amount": 999})
    result = backtest(db_client, agent)
    assert (result["good"]["calls"], result["other"]["calls"], result["runs"]) == (1, 0, [])


def test_only_the_newest_runs_are_listed_and_all_are_counted(
    db_client: TestClient, db_session: Session, agent: Agent
) -> None:
    runs = [
        run_with(db_session, agent, {"amount": 999}, started_at=T0 + timedelta(minutes=n)) for n in range(55)
    ]
    result = backtest(db_client, agent)
    assert result["good"]["runs_blocked"] == 55
    assert [run["execution_id"] for run in result["runs"]] == [run.id for run in reversed(runs)][:50]


def test_numbers_beyond_what_json_readers_take(
    db_client: TestClient, db_session: Session, agent: Agent
) -> None:
    run_with(db_session, agent, {"amount": 10**400})
    good = backtest(db_client, agent)["good"]
    assert (good["blocked"], good["highest"]) == (1, None)


def test_decimal_limits_are_exact(db_client: TestClient, db_session: Session, agent: Agent) -> None:
    run_with(db_session, agent, {"amount": 0.1}, {"amount": 0.10000000000000002})
    assert backtest(db_client, agent, "0.1")["good"]["blocked"] == 1


def test_a_tool_that_was_never_called(db_client: TestClient, agent: Agent) -> None:
    result = backtest(db_client, agent)
    assert result["good"] == result["other"]
    assert (result["good"]["runs"], result["good"]["highest"], result["runs"]) == (0, None, [])


@pytest.mark.parametrize("limit", ["a lot", "nan", "inf", "1e999999", ""])
def test_a_limit_that_is_no_number(db_client: TestClient, agent: Agent, limit: str) -> None:
    query = {"tool_name": "refund", "field": "amount", "max_value": limit}
    assert db_client.get(f"/api/v1/agents/{agent.id}/backtest", params=query).status_code in (400, 422)


def test_an_unknown_agent(db_client: TestClient) -> None:
    query = {"tool_name": "refund", "field": "amount", "max_value": 1}
    assert (
        db_client.get(
            "/api/v1/agents/agt_00000000000000000000000000000000/backtest", params=query
        ).status_code
        == 404
    )
