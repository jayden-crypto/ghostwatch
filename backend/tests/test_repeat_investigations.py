"""An agent with a lasting problem is investigated once, not after every run. A new problem always is."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Agent, Anomaly, Investigation
from app.services.anomaly.engine import has_new_problem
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
    ("tool", "investigated", "values", "trigger"),
    [
        ("wipe", {"unexpected_pattern": "high"}, {}, None),
        ("wipe", {"unexpected_pattern": "high", "token_spike": "high"}, {}, None),
        ("wipe", {"token_spike": "high"}, {}, "auto_anomaly"),  # another problem
        ("read", {"unexpected_pattern": "low"}, {}, "auto_anomaly"),  # it was harmless then
        ("wipe", {"unexpected_pattern": "high"}, {"status": "failed"}, "auto_anomaly"),  # there is no report
    ],
)
def test_what_counts_as_investigated_before(
    db_client: TestClient,
    db_session: Session,
    auth: dict,
    agent: Agent,
    tool: str,
    investigated: dict[str, str],
    values: dict[str, str],
    trigger: str | None,
) -> None:
    earlier = later_run(db_session, agent, 1, tool)
    for type_, severity in investigated.items():
        make_anomaly(db_session, earlier, type=type_, severity=severity)
    make_investigation(db_session, earlier, **{"status": "completed", **values})
    # Somebody else's problem doesn't count.
    other = make_execution(db_session, make_agent(db_session, slug="other"), status="completed")
    make_investigation(db_session, other, created_at=T0 + MINUTE)
    assert finish_with(db_client, db_session, auth, agent, 2, "wipe")[1] == trigger


# What a problem is about


def call(
    name: str, times: int = 1, *, fails: bool = False, input_: Any = None, **metadata: Any
) -> list[dict]:
    one = {"name": name, "step_type": "tool_call", "tool_name": name, "input": input_, "metadata": metadata}
    return [{**one, "fails": fails}] * times


def step_events(calls: list[dict], first_seq: int = 1, start: int = 0) -> list[dict]:
    """The events of these calls, one after the other. They start `start` ms after T0."""
    events: list[dict] = []
    for one in calls:
        values, step_id = dict(one), new_step_id()
        end = ev.step_failed if values.pop("fails") else ev.step_completed
        events.append(ev.step_started(first_seq + len(events), step_id, start + 10, **values))
        events.append(end(first_seq + len(events), step_id, start + 20))
    return events


class Runs:
    """Runs of one agent that end as completed, one after the other, through the real endpoint."""

    def __init__(self, client: TestClient, session: Session, auth: dict, agent: Agent) -> None:
        self.client, self.session, self.auth, self.agent = client, session, auth, agent
        self.count = 0

    def investigated(
        self, *calls: list[dict], left_open: str | None = None, duration_ms: int = 1000, **config: Any
    ) -> bool:
        """Do these calls in one run. Whether it was investigated."""
        self.count += 1
        started_at = T0 + self.count * MINUTE
        start = self.count * 60_000  # the events count from T0, in ms
        self.run = make_execution(self.session, self.agent, started_at=started_at, config=config)
        events = step_events([one for group in calls for one in group], start=start)
        if left_open:
            events.append(ev.step_started(len(events) + 1, new_step_id(), start + 30, name=left_open))
        events.append(ev.execution_completed(len(events) + 1, start + duration_ms))
        assert post_events(self.client, self.auth, self.run.id, events).status_code == 202
        query = select(Investigation.id).where(Investigation.execution_id == self.run.id)
        return self.session.scalar(query) is not None

    def anomaly(self, type_: str) -> Anomaly:
        return anomalies_of(self.session, self.run.id)[type_]


@pytest.fixture
def runs(db_client: TestClient, db_session: Session, auth: dict) -> Runs:
    """Of an agent without a baseline."""
    return Runs(db_client, db_session, auth, make_agent(db_session))


@pytest.fixture
def known_runs(db_client: TestClient, db_session: Session, auth: dict, agent: Agent) -> Runs:
    return Runs(db_client, db_session, auth, agent)


SEND_AND_LOG = {"expected_steps": ["send", "log"]}
PROBLEMS: dict[str, tuple[str, tuple[list, dict], tuple[list, dict]]] = {
    "failing tool": (
        "repeated_tool_failure",
        ([call("lookup_a", 3, fails=True)], {}),
        ([call("lookup_b", 4, fails=True)], {}),
    ),
    "repeated step": (
        "repeated_step",
        ([call("lookup_a", 12, input_={"q": 1})], {}),
        ([call("lookup_b", 13, input_={"q": 1})], {}),
    ),
    "missing step": (
        "ghost_completion",
        ([call("log")], SEND_AND_LOG),
        ([call("send")], SEND_AND_LOG),
    ),
    "step left open": (
        "ghost_completion",
        ([call("send")], {"left_open": "export"}),
        ([call("send")], {"left_open": "import"}),
    ),
    "no steps at all": (
        "ghost_completion",
        ([call("log")], SEND_AND_LOG),
        ([], {"expected_steps": ["send"]}),
    ),
    "limit": (
        "run_limit_exceeded",
        ([call("log", 3)], {"limits": {"max_steps": 2}}),
        ([call("log", 1)], {"limits": {"max_duration_ms": 50}}),
    ),
}


@pytest.mark.parametrize("problem", PROBLEMS)
@pytest.mark.parametrize("status", ["open", "acknowledged", "expected", "resolved"])
def test_a_new_problem_of_the_same_type_is_investigated_and_the_same_one_is_not(
    runs: Runs, problem: str, status: str
) -> None:
    type_, (first, first_config), (second, second_config) = PROBLEMS[problem]
    assert runs.investigated(*first, **first_config)
    investigated = runs.anomaly(type_)
    assert not runs.investigated(*first, **first_config)
    assert runs.anomaly(type_).severity in ("high", "critical")  # it is flagged all the same

    investigated.status = status
    runs.session.flush()
    assert runs.investigated(*first, **first_config) == (status == "resolved")
    assert runs.investigated(*second, **second_config)
    assert not runs.investigated(*second, **second_config)


def test_a_new_tool(known_runs: Runs) -> None:
    runs, search = known_runs, call("web_search")
    assert runs.investigated(search, call("wipe"))
    assert runs.investigated(search, call("transfer_money"))
    assert not runs.investigated(search, call("transfer_money"))
    assert runs.investigated(search, call("transfer_money"), call("wipe"))
    assert not runs.investigated(search, call("wipe"))  # nothing new in it
    # Harmless new tools are no reason.
    assert not runs.investigated(search, call("read", side_effects=False), call("wipe"))


def test_a_new_tool_is_found_among_more_than_the_evidence_has_room_for(known_runs: Runs) -> None:
    runs, search = known_runs, call("web_search")
    many = [call(f"write_{number}") for number in range(12)]
    assert runs.investigated(search, *many)
    assert len(runs.anomaly("unexpected_pattern").evidence) == 10
    assert not runs.investigated(search, call("write_11"))
    assert runs.investigated(search, *many, call("transfer_money"))


def test_a_second_failing_tool_does_not_hide_behind_the_first(runs: Runs) -> None:
    a, b = call("a", 3, fails=True), call("b", 3, fails=True)
    assert runs.investigated(a)
    assert runs.investigated(a, b)
    explanation = runs.anomaly("repeated_tool_failure").explanation
    assert explanation.endswith(" in one execution. Other tools that failed that often: b.")
    assert not runs.investigated(b)


def test_a_tool_that_fails_in_run_after_run_does_not_hide_either(runs: Runs) -> None:
    often, once = call("a", 3, fails=True), call("b", fails=True)
    assert runs.investigated(often, once)  # because of a
    assert not runs.investigated(often, once)
    assert runs.investigated(often, once)  # the third run in a row in which b fails
    explanation = runs.anomaly("repeated_tool_failure").explanation
    assert explanation.endswith(" Tools whose last call failed in 3 executions in a row: b.")
    assert not runs.investigated(often, once)
    assert not runs.investigated(once)  # b alone is known by now
    assert runs.anomaly("repeated_tool_failure").title == "Tool b failed in 3 executions in a row"


def test_a_shorter_loop_does_not_hide_behind_a_longer_one(runs: Runs) -> None:
    def loop(name: str, times: int) -> list[dict]:
        return call(name, times, input_={"q": 1})

    assert runs.investigated(loop("a", 20))
    assert runs.investigated(loop("a", 20), loop("b", 10))
    explanation = runs.anomaly("repeated_step").explanation
    assert explanation.endswith(" are not counted. Other steps repeated that often: b.")
    assert not runs.investigated(loop("a", 10), loop("b", 20))
    assert not runs.investigated(loop("a", 20), loop("c", 9))


def test_a_spike_is_about_the_whole_run(known_runs: Runs) -> None:
    runs = known_runs
    assert runs.investigated(call("web_search"), duration_ms=9000)
    investigated = runs.anomaly("duration_spike")
    assert not runs.investigated(call("web_search"), duration_ms=12_000)
    investigated.status = "expected"
    runs.session.flush()
    assert not runs.investigated(call("web_search"), duration_ms=13_000)
    assert "duration_spike" not in anomalies_of(runs.session, runs.run.id)
    # It is only raised again beyond what was accepted, and nobody has accepted this one.
    assert runs.investigated(call("web_search"), duration_ms=20_000)


def test_what_a_run_was_about_does_not_change_with_later_runs(known_runs: Runs) -> None:
    """The names are found again when they are needed, so the rules have to see the history of that time."""
    runs, search = known_runs, call("web_search")
    runs.investigated(search, call("lookup", fails=True), call("wipe"))
    first = runs.run
    for _ in range(25):
        runs.investigated(search, call("lookup", fails=True))
    assert "repeated_tool_failure" in anomalies_of(runs.session, runs.run.id)
    assert list(anomalies_of(runs.session, first.id)) == ["unexpected_pattern"]
    runs.investigated(search, call("wipe"))
    assert not has_new_problem(runs.session, runs.run, first)
    runs.investigated(search, call("lookup"), call("transfer_money"))
    assert has_new_problem(runs.session, runs.run, first)


def test_a_problem_that_the_rules_do_not_find_any_more_counts_as_new(known_runs: Runs) -> None:
    """Nobody can tell what it was about."""
    runs = known_runs
    first = later_run(runs.session, runs.agent, 1)  # has not called any new tool
    make_anomaly(runs.session, first, type="unexpected_pattern", severity="high")
    make_investigation(runs.session, first, status="completed")
    runs.count = 1
    assert runs.investigated(call("web_search"), call("wipe"))
