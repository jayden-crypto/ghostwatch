"""Rule repeated_step, and the rules that also run while an execution is still going."""

import threading
from collections.abc import Iterator
from datetime import timedelta

import ghostwatch as gw
import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import sweeper
from app.db import get_engine, new_session
from app.models import Anomaly, Execution, Investigation
from app.services.anomaly import engine, rules
from app.services.anomaly.engine import evaluate, evaluate_running
from app.services.anomaly.repeats import Repeat, StepCall, load_repeat, longest_repeat, repeat_at_end
from app.services.anomaly.rules import RuleInput
from app.services.anomaly.thresholds import REPEATED_STEP_LIMIT
from tests import events as ev
from tests.events import new_step_id, post_events
from tests.factories import T0, make_agent, make_execution, make_step
from tests.test_anomaly_rules import assert_well_formed, execution
from tests.test_sdk_e2e import init_sdk

BLOCKED = {
    "type": "SideEffectBlocked",
    "message": "refund was not run: this run was paused",
    "stacktrace": None,
}


def calls(*steps: str) -> list[StepCall]:
    """Steps in short form: "tool:A" is a tool call with input A, "llm:A" a model call, "tool:?" one whose
    input is not known, "poll!A" one that is left out, and "tool:A*" one that is still running."""
    result = []
    for ordinal, step in enumerate(steps, 1):
        name, input_ = step.strip("*").replace("!", ":").split(":")
        result.append(
            StepCall(
                id=f"stp_{ordinal}",
                ordinal=ordinal,
                type="llm_call" if name == "llm" else "custom" if name == "plain" else "tool_call",
                name=name,
                tool_name=None if name in ("llm", "plain") else name,
                input_digest=None if input_ == "?" else input_,
                has_ended=not step.endswith("*"),
                left_out="!" in step,
            )
        )
    return result


def count(*steps: str) -> int:
    repeat = longest_repeat(calls(*steps))
    return repeat.count if repeat else 0


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        ([], 0),
        (["tool:A"], 1),
        (["tool:A"] * 12, 12),
        (["tool:A", "tool:B"] * 12, 12),  # A-B-A-B: the first A is not counted, B was still new after it
        (["llm:A", "llm:B"] * 12, 12),
        ([step for n in range(12) for step in (f"llm:{n}", "tool:A")], 12),  # a growing model history
        ([step for n in range(12) for step in (f"edit:{n}", "test:A")], 1),  # new work in between
        ([f"tool:{n}" for n in range(12)], 1),
        (["tool:?"] * 12, 0),  # not known to be the same
        (["plain:?"] * 12, 0),
        (["tool:A"] * 6 + ["tool:?"] + ["tool:A"] * 6, 6),  # an unknown input may well be new work
        (["poll!A"] * 12, 0),
        (["poll!A", "tool:A"] * 12, 12),  # a declared tool does not hide the loop around it
        ([step for n in range(12) for step in (f"poll!{n}", "tool:A")], 12),  # nor with new arguments
        (["tool:A"] * 12 + ["tool:B"], 12),  # what was found once stays found
        (["tool:A"] * 11 + ["tool:A*"], 11),  # it may still turn out to have been blocked
        (["tool:A"] * 6 + ["tool:B*"] + ["tool:A"] * 6, 6),  # new work counts from its start
    ],
)
def test_longest_repeat(steps: list[str], expected: int) -> None:
    assert count(*steps) == expected


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        (["tool:A"] * 3, 3),
        (["tool:A"] * 3 + ["tool:A*"], 3),  # the next one had started: still repeating
        (["llm:1", "tool:A", "llm:2", "tool:A", "llm:3", "tool:A", "llm:4"], 3),  # in the middle of a round
        (["tool:A"] * 3 + ["tool:B"], 1),  # it called something new
        (["tool:A"] * 3 + ["tool:B*"], 0),
        (["tool:A"] * 3 + ["llm:1"], 1),  # the next one was due, and something else came
        (["tool:A"] * 3 + ["llm:1", "llm:2", "plain:x"], 1),
        (["tool:A"] * 5 + ["tool:B"] * 2, 2),  # the longest one was over
        (["poll!A"] * 3, 0),
        ([], 0),
    ],
)
def test_repeat_at_end(steps: list[str], expected: int) -> None:
    repeat = repeat_at_end(calls(*steps))
    assert (repeat.count if repeat else 0) == expected


def test_the_repeat_names_its_first_and_last_step() -> None:
    repeat = longest_repeat(calls("tool:A", "tool:B", "tool:A", "tool:B", "tool:B", "tool:C"))
    assert repeat == Repeat("tool", 3, "stp_2", 2, "stp_5", 5)


def test_more_steps_never_lower_the_count() -> None:
    steps = calls(*["tool:A", "llm:1", "tool:A", "tool:B", "tool:A", "tool:B", "tool:?", "tool:A"] * 3)
    counts = [longest_repeat(steps[:length]).count for length in range(1, len(steps) + 1)]
    assert counts == sorted(counts)


@pytest.mark.parametrize("pending", ["tool:A", "tool:B", "tool:C"])
def test_a_step_that_ends_later_never_lowers_the_count(pending: str) -> None:
    """However it ends: normally, or blocked by a pause and so left out."""
    before, after = ["tool:A", "tool:B"] * 3, ["tool:B", "tool:A"] * 4
    while_it_runs = count(*before, pending + "*", *after)
    assert while_it_runs <= count(*before, pending, *after)
    assert while_it_runs <= count(*before, pending.replace(":", "!"), *after)


def rule_input(count: int, name: str = "lookup_order") -> RuleInput:
    first, last = "stp_" + "1" * 32, "stp_" + "2" * 32
    return RuleInput(execution(), [], repeat=Repeat(name, count, first, 3, last, 40, '{"order_id":"A-1"}'))


def test_repeated_step_fires_at_the_limit() -> None:
    draft = rules.repeated_step(rule_input(REPEATED_STEP_LIMIT))
    assert_well_formed(draft, "repeated_step", "high")
    assert draft.title == "lookup_order repeated 10 times with the same input"
    assert "from step 3 to step 40" in draft.explanation
    assert "Rule fires at 10 or more" in draft.explanation
    assert [item["observed"] for item in draft.evidence] == [10, 3, 40]
    assert draft.evidence[0]["excerpt"] == '{"order_id":"A-1"}'


def test_repeated_step_non_firing_cases() -> None:
    assert rules.repeated_step(rule_input(REPEATED_STEP_LIMIT - 1)) is None
    assert rules.repeated_step(RuleInput(execution(), [])) is None


def test_repeated_step_title_stays_within_80_characters() -> None:
    draft = rules.repeated_step(rule_input(12, name="n" * 90))
    assert draft.title == "One step repeated 12 times with the same input"


# stored steps


def tool_steps(session: Session, run: Execution, *inputs: object, **values: object) -> None:
    start = run.step_count
    for ordinal, input_ in enumerate(inputs, start + 1):
        defaults = {"name": "lookup", "type": "tool_call", "tool_name": "lookup", "input": input_}
        make_step(session, run, ordinal, **{**defaults, **values})
    run.step_count = start + len(inputs)
    session.flush()


def test_stored_inputs_are_compared_by_value(db_session: Session) -> None:
    run = make_execution(db_session, make_agent(db_session))
    tool_steps(db_session, run, {"a": 1, "b": 2}, {"b": 2, "a": 1}, {"a": 1, "b": 2})
    repeat = load_repeat(db_session, run.id)
    assert (repeat.count, repeat.first_ordinal, repeat.last_ordinal) == (3, 1, 3)
    assert repeat.input_excerpt == '{"a":1,"b":2}'


@pytest.mark.parametrize(
    ("input_", "values"),
    [
        (None, {}),
        ({"_truncated": True, "original_bytes": 70_000, "preview": "same start"}, {}),
        ({"job": 1}, {"metadata_": {"side_effects": False, "may_repeat": True}}),
        ({"order_id": "A-1"}, {"status": "failed", "error": BLOCKED}),
    ],
    ids=["not recorded", "truncated", "may_repeat", "blocked"],
)
def test_steps_that_never_count(db_session: Session, input_: object, values: dict) -> None:
    run = make_execution(db_session, make_agent(db_session))
    tool_steps(db_session, run, *[input_] * 12, **values)
    assert load_repeat(db_session, run.id) is None


@pytest.mark.parametrize(
    ("outputs", "severity"),
    [
        (["pending"] * 12, "high"),  # nobody can tell this from a loop
        (["pending"] * 11 + ["done"], "low"),
        (list(range(12)), "low"),
        (["sent"] + ["sent already"] * 11, "high"),
        (["a", "b"] * 6, "high"),
        ([None] * 12, "high"),
    ],
)
def test_a_tool_whose_last_answer_is_new_was_probably_polled(
    db_session: Session, outputs: list, severity: str
) -> None:
    run = make_execution(db_session, make_agent(db_session), started_at=T0)
    for output in outputs:
        tool_steps(db_session, run, {"job": 1}, output=output)
    (created,) = evaluate_running(db_session, run.id)
    assert (created.type, created.severity) == ("repeated_step", severity)
    assert ("waiting for something" in created.explanation) == (severity == "low")


def test_a_poll_that_ends_well_takes_the_alarm_back(db_session: Session) -> None:
    run = make_execution(db_session, make_agent(db_session), started_at=T0)
    tool_steps(db_session, run, *[{"job": 1}] * 11, output="pending")
    (created,) = evaluate_running(db_session, run.id)
    assert created.severity == "high"
    tool_steps(db_session, run, {"job": 1}, output="done")
    run.status, run.ended_at, run.duration_ms = "completed", T0, 900
    evaluate(db_session, run)
    assert created.severity == "low"


# while the execution is running


@pytest.fixture
def looping(db_session: Session) -> Execution:
    run = make_execution(db_session, make_agent(db_session), started_at=T0)
    tool_steps(db_session, run, *[{"order_id": "A-1"}] * 12)
    return run


def anomalies(session: Session, run: Execution) -> dict[str, Anomaly]:
    rows = session.scalars(select(Anomaly).where(Anomaly.execution_id == run.id)).all()
    return {row.type: row for row in rows}


def investigations(session: Session, run: Execution) -> list[Investigation]:
    return list(session.scalars(select(Investigation).where(Investigation.execution_id == run.id)))


def test_a_loop_is_flagged_while_it_runs_and_only_once(db_session: Session, looping: Execution) -> None:
    (created,) = evaluate_running(db_session, looping.id)
    assert (created.type, created.severity, created.status) == ("repeated_step", "high", "open")
    assert created.title == "lookup repeated 12 times with the same input"
    assert created.explanation.endswith(engine.STILL_RUNNING)

    tool_steps(db_session, looping, *[{"order_id": "A-1"}] * 5)
    assert evaluate_running(db_session, looping.id) == []
    assert set(anomalies(db_session, looping)) == {"repeated_step"}
    assert looping.status == "running"
    assert investigations(db_session, looping) == []  # nothing is investigated before the run has ended


def test_the_end_of_the_run_updates_the_anomaly_and_investigates(
    db_client: TestClient, db_session: Session, auth: dict, looping: Execution
) -> None:
    (created,) = evaluate_running(db_session, looping.id)
    created.status = "acknowledged"
    before = (created.id, created.detected_at)
    tool_steps(db_session, looping, *[{"order_id": "A-1"}] * 8)

    assert post_events(db_client, auth, looping.id, [ev.execution_completed(1, 900)]).status_code == 202

    (anomaly,) = anomalies(db_session, looping).values()
    assert (anomaly.id, anomaly.detected_at) == before
    assert anomaly.status == "acknowledged"
    assert anomaly.title == "lookup repeated 20 times with the same input"
    assert anomaly.evidence[0]["observed"] == 20
    assert engine.STILL_RUNNING not in anomaly.explanation
    # Raised before the end, so it is not new now. The run is investigated all the same.
    (investigation,) = investigations(db_session, looping)
    assert investigation.trigger == "auto_anomaly"
    assert evaluate(db_session, looping) == []


def test_a_failing_loop_raises_the_failure_rules_too(
    db_client: TestClient, db_session: Session, auth: dict
) -> None:
    run = make_execution(db_session, make_agent(db_session))
    events = []
    for attempt in range(1, 13):
        step = new_step_id()
        call = {"name": "kb", "step_type": "tool_call", "tool_name": "kb", "input": {"q": 1}}
        events += [
            ev.step_started(2 * attempt - 1, step, attempt, attempt=attempt, **call),
            ev.step_failed(2 * attempt, step, attempt, error={"type": "HTTPError", "message": "503"}),
        ]
    post_events(db_client, auth, run.id, events)
    assert {a.type for a in evaluate_running(db_session, run.id)} == {
        "repeated_tool_failure",
        "excessive_retries",
        "repeated_step",
    }


def test_a_retry_counts_while_the_run_goes_on_only_once_it_has_ended(db_session: Session) -> None:
    """Until then nobody knows whether a pause has blocked it."""
    run = make_execution(db_session, make_agent(db_session))
    for ordinal in (1, 2):
        make_step(db_session, run, ordinal, name="kb", tool_name="kb", status="failed", attempt=ordinal)
    third = make_step(db_session, run, 3, name="kb", tool_name="kb", status="running", attempt=3)
    assert evaluate_running(db_session, run.id) == []
    third.status = "completed"
    db_session.flush()
    assert [anomaly.type for anomaly in evaluate_running(db_session, run.id)] == ["excessive_retries"]


def test_rules_that_could_become_untrue_wait_for_the_end(db_session: Session) -> None:
    """A step still running, a missing expected step, and a third failure in a row: every one of them can
    look different once this run or an earlier one has ended."""
    agent = make_agent(db_session)
    for index in range(1, 8):
        earlier = make_execution(
            db_session,
            agent,
            status="completed",
            started_at=T0 - timedelta(hours=index),
            duration_ms=10,
            step_count=1,
        )
        make_step(db_session, earlier, 1, name="kb", tool_name="kb", status="failed")
    run = make_execution(db_session, agent, started_at=T0, config={"expected_steps": ["submit"]})
    tool_steps(db_session, run, *range(8), status="running")  # each with a new input
    make_step(db_session, run, 9, name="kb", tool_name="kb", status="failed", error={"message": "503"})
    run.step_count = 9
    # A new tool and far more steps than usual: nothing can take those back.
    assert [anomaly.type for anomaly in evaluate_running(db_session, run.id)] == ["unexpected_pattern"]

    run.status = "completed"
    assert {anomaly.type for anomaly in evaluate(db_session, run)} == {
        "ghost_completion",
        "repeated_tool_failure",
    }


def test_only_running_executions_are_checked(db_session: Session, looping: Execution) -> None:
    looping.status = "completed"
    db_session.flush()
    assert sweeper.check_running_executions(db_session) == 0
    assert evaluate_running(db_session, looping.id) == []


def test_one_failing_check_does_not_stop_the_others(
    db_session: Session, looping: Execution, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_execution(db_session, make_agent(db_session), id="exe_" + "0" * 32)
    db_session.commit()
    real = engine.evaluate_running

    def fail_for_one(session: Session, execution_id: str) -> list[Anomaly]:
        if execution_id != looping.id:
            raise RuntimeError("boom")
        return real(session, execution_id)

    monkeypatch.setattr(engine, "evaluate_running", fail_for_one)
    assert sweeper.check_running_executions(db_session) == 1


# with real transactions


@pytest.fixture
def committed(migrated_database: None) -> Iterator[Session]:
    """A session that commits for real, which other connections can see. The tables are emptied after."""
    try:
        with new_session() as session:
            yield session
    finally:
        with get_engine().begin() as connection:
            connection.execute(text("TRUNCATE investigations, anomalies, steps, executions, agents CASCADE"))


def test_a_check_waits_for_a_batch_that_ends_the_run_and_adds_nothing(committed: Session) -> None:
    """Both want to raise the same anomaly at the same time. Neither may wait for the other forever."""
    run = make_execution(committed, make_agent(committed))
    tool_steps(committed, run, *[{"order_id": "A-1"}] * 12)
    committed.commit()
    committed.scalars(select(Execution).where(Execution.id == run.id).with_for_update()).one()

    result = []

    def check() -> None:
        with new_session() as session:
            result.append(evaluate_running(session, run.id))

    thread = threading.Thread(target=check, daemon=True)
    thread.start()
    thread.join(0.5)
    assert thread.is_alive()  # it has found the loop and waits for the row

    run.status = "completed"
    assert [anomaly.type for anomaly in evaluate(committed, run)] == ["repeated_step"]
    committed.commit()
    thread.join(5)
    assert result == [[]]
    assert len(anomalies(committed, run)) == 1


# through the SDK and the running app


@gw.tool(side_effects=False)
def lookup_order(order_id: str) -> dict:
    return {"order": order_id}


@gw.tool(side_effects=False, may_repeat=True)
def check_job(job_id: str) -> dict:
    return {"status": "pending"}


@pytest.mark.parametrize(("tool", "expected"), [(lookup_order, ["repeated_step"]), (check_job, [])])
def test_the_running_app_flags_a_loop_before_it_ends(live_api: str, tool: object, expected: list) -> None:
    init_sdk(live_api)
    with httpx2.Client(base_url=live_api) as http, gw.execution(input={}) as run:
        for _ in range(15):
            tool("A-1")
        assert gw.flush()
        url = f"/executions/{run.id}/trace"
        wait = threading.Event()
        trace = http.get(url).json()
        for _ in range(100 if expected else 5):  # the app sweeps every 0.1 s
            if trace["anomalies"]:
                break
            wait.wait(0.1)
            trace = http.get(url).json()
        assert trace["execution"]["status"] == "running"
        assert [anomaly["type"] for anomaly in trace["anomalies"]] == expected
