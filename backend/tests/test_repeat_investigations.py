"""An agent with a lasting problem is investigated once, not after every run."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Agent, Investigation
from tests import events as ev
from tests.events import new_step_id, post_events
from tests.factories import T0, make_agent, make_anomaly, make_execution, make_investigation
from tests.test_anomaly_engine import anomalies_of, seed_baseline
from tests.test_expected import MINUTE, later_run, mark


@pytest.fixture
def agent(db_session: Session) -> Agent:
    """20 ordinary runs with one web_search call each."""
    agent = make_agent(db_session)
    seed_baseline(db_session, agent)
    return agent


def finish_with(
    client: TestClient, session: Session, auth: dict, agent: Agent, minutes: int, tool: str, **end: Any
):
    """A real run that calls a tool and ends. Returns it and whether an investigation was started."""
    run = make_execution(session, agent, started_at=T0 + minutes * MINUTE)
    search, step = new_step_id(), new_step_id()
    last = ev.execution_failed(5, 1000, error=end["error"]) if end else ev.execution_completed(5, 1000)
    events = [
        ev.step_started(1, search, 10, name="web_search", step_type="tool_call", tool_name="web_search"),
        ev.step_completed(2, search, 20, tokens_input=1000),
        ev.step_started(3, step, 30, name=tool, step_type="tool_call", tool_name=tool),
        ev.step_completed(4, step, 40),
        last,
    ]
    assert post_events(client, auth, run.id, events).status_code == 202
    return run, session.scalar(select(Investigation.trigger).where(Investigation.execution_id == run.id))


@pytest.mark.parametrize(
    ("status", "third"),
    [("open", None), ("acknowledged", None), ("resolved", "auto_anomaly"), ("expected", None)],
)
def test_the_same_problem_is_investigated_once(
    db_client: TestClient, db_session: Session, auth: dict, agent: Agent, status: str, third: str | None
) -> None:
    first, trigger = finish_with(db_client, db_session, auth, agent, 1, "wipe")
    assert trigger == "auto_anomaly"
    second, trigger = finish_with(db_client, db_session, auth, agent, 2, "wipe")
    assert (anomalies_of(db_session, second.id)["unexpected_pattern"].severity, trigger) == ("high", None)

    # The third one is compared with the first: the second was not investigated.
    mark(db_session, first, "unexpected_pattern", status)
    run, trigger = finish_with(db_client, db_session, auth, agent, 3, "wipe")
    assert trigger == third
    assert (anomalies_of(db_session, run.id) == {}) == (status == "expected")


def test_a_failure_is_always_investigated(
    db_client: TestClient, db_session: Session, auth: dict, agent: Agent
) -> None:
    error = {"type": "RuntimeError", "message": "no", "stacktrace": None}
    for minutes in (1, 2, 3):
        _, trigger = finish_with(db_client, db_session, auth, agent, minutes, "web_search", error=error)
        assert trigger == "auto_failure"


@pytest.mark.parametrize(
    ("investigated", "values", "trigger"),
    [
        ({"unexpected_pattern": "high"}, {}, None),
        ({"unexpected_pattern": "high", "token_spike": "high"}, {}, None),
        ({"token_spike": "high"}, {}, "auto_anomaly"),  # another problem
        ({"unexpected_pattern": "low"}, {}, "auto_anomaly"),  # it was harmless then
        ({"unexpected_pattern": "high"}, {"status": "failed"}, "auto_anomaly"),  # there is no report
    ],
)
def test_what_counts_as_investigated_before(
    db_client: TestClient,
    db_session: Session,
    auth: dict,
    agent: Agent,
    investigated: dict[str, str],
    values: dict[str, str],
    trigger: str | None,
) -> None:
    earlier = later_run(db_session, agent, 1)
    for type_, severity in investigated.items():
        make_anomaly(db_session, earlier, type=type_, severity=severity)
    make_investigation(db_session, earlier, **{"status": "completed", **values})
    # Somebody else's problem doesn't count.
    other = make_execution(db_session, make_agent(db_session, slug="other"), status="completed")
    make_investigation(db_session, other, created_at=T0 + MINUTE)
    assert finish_with(db_client, db_session, auth, agent, 2, "wipe")[1] == trigger
