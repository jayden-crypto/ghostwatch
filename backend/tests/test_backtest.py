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


# -- suggested limits -----------------------------------------------------------------------------


def suggestions(client: TestClient, execution: Execution) -> dict[str, Any]:
    response = client.get(f"/api/v1/executions/{execution.id}/limit-suggestions")
    assert response.status_code == 200, response.text
    return response.json()


def good_runs(session: Session, agent: Agent, *inputs: Any) -> None:
    """Before T0, when the others start."""
    for number, value in enumerate(inputs, 1):
        run_with(session, agent, value, started_at=T0 - timedelta(hours=number))


def test_a_number_higher_than_in_every_good_run(
    db_client: TestClient, db_session: Session, agent: Agent
) -> None:
    good_runs(
        db_session, agent, *({"order": "A", "amount": amount, "days": 3} for amount in (20, 45, 189, 5, 7))
    )
    bad = run_with(db_session, agent, {"amount": 60, "days": 3}, {"amount": 50_000}, status="failed")
    result = suggestions(db_client, bad)
    assert result["reason"] is None
    (found,) = result["suggestions"]  # not for `days`
    assert (found["observed"], found["code"]) == (50_000, 'gw.max_value("amount", 189)')
    trace = db_client.get(f"/api/v1/executions/{bad.id}/trace").json()
    assert found["step_id"] == trace["steps"][1]["id"]
    assert found["backtest"] == backtest(db_client, agent, 189)
    assert (found["backtest"]["good"]["blocked"], found["backtest"]["other"]["blocked"]) == (0, 1)


@pytest.mark.parametrize(
    ("good", "value", "reason"),
    [
        (5, {"amount": 100}, "nothing_unusual"),
        (5, {"amount": -100}, "nothing_unusual"),  # only a highest value can be declared
        (4, {"amount": 50_000}, "too_few_good_runs"),
        (5, {"total": 50_000}, "too_few_good_runs"),
        (5, {"order": "A", "paid": True, "lines": [50_000], "amount": "50000"}, "no_numbers"),
        (5, {"_truncated": True, "original_bytes": 70_000, "preview": "{"}, "no_numbers"),
        (5, [50_000], "no_numbers"),
        (5, 50_000, "no_numbers"),
        (5, None, "no_numbers"),
    ],
)
def test_why_there_is_no_suggestion(
    db_client: TestClient, db_session: Session, agent: Agent, good: int, value: Any, reason: str
) -> None:
    good_runs(db_session, agent, *[{"amount": 100}] * good)
    bad = run_with(db_session, agent, value, status="failed")
    assert suggestions(db_client, bad) == {"suggestions": [], "reason": reason}


def test_a_bad_run_that_nobody_noticed(db_client: TestClient, db_session: Session, agent: Agent) -> None:
    """It completed without an anomaly, so it counts as good. That must not hide what is unusual about it."""
    good_runs(db_session, agent, *[{"amount": 100}] * 5)
    bad = run_with(db_session, agent, {"amount": 50_000})
    (found,) = suggestions(db_client, bad)["suggestions"]
    assert found["code"] == 'gw.max_value("amount", 100)'
    assert [run["execution_id"] for run in found["backtest"]["runs"]] == [bad.id]
    assert found["backtest"]["good"]["blocked"] == 1  # it is this run

    again = run_with(db_session, agent, {"amount": 50_000}, started_at=T0 + timedelta(hours=1))
    assert (
        suggestions(db_client, bad)["suggestions"][0]["code"] == found["code"]
    )  # a later run changes nothing
    assert suggestions(db_client, again)["reason"] == "nothing_unusual"  # the first one counts as good


@pytest.mark.parametrize(
    ("highest", "code"),
    [
        (0.1, 'gw.max_value("amount", 0.1)'),
        (100.0, 'gw.max_value("amount", 100)'),
        (-5, 'gw.max_value("amount", -5)'),
    ],
)
def test_the_suggested_limit_stops_no_good_run(
    db_client: TestClient, db_session: Session, agent: Agent, highest: float, code: str
) -> None:
    good_runs(db_session, agent, *[{"amount": highest}] * 5)
    (found,) = suggestions(db_client, run_with(db_session, agent, {"amount": 10**400}, status="failed"))[
        "suggestions"
    ]
    assert (found["code"], found["observed"], found["backtest"]["good"]["blocked"]) == (code, None, 0)


def test_a_whole_number_that_no_float_can_hold(
    db_client: TestClient, db_session: Session, agent: Agent
) -> None:
    highest = 2**53 + 1
    good_runs(db_session, agent, *[{"amount": highest}] * 5)
    same = run_with(db_session, agent, {"amount": highest}, status="failed")
    assert suggestions(db_client, same)["reason"] == "nothing_unusual"
    (found,) = suggestions(db_client, run_with(db_session, agent, {"amount": highest + 1}, status="failed"))[
        "suggestions"
    ]
    assert found["code"] == f'gw.max_value("amount", {highest})'
    assert found["backtest"]["good"]["blocked"] == 0


def test_good_runs_without_the_argument_say_nothing_about_it(
    db_client: TestClient, db_session: Session, agent: Agent
) -> None:
    good_runs(db_session, agent, {"amount": 10, "discount": 5}, *[{"amount": 10}] * 4)
    bad = run_with(db_session, agent, {"amount": 10, "discount": 6}, status="failed")
    assert suggestions(db_client, bad)["reason"] == "nothing_unusual"  # `amount` could be compared
    only = run_with(db_session, agent, {"discount": 6}, status="failed")
    assert suggestions(db_client, only)["reason"] == "too_few_good_runs"


def test_suggestions_for_an_unknown_run(db_client: TestClient) -> None:
    path = "/api/v1/executions/exe_00000000000000000000000000000000/limit-suggestions"
    assert db_client.get(path).status_code == 404
