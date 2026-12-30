"""The signature stuck_in_loop: a run failed or timed out while it was still repeating itself."""

import pytest
from sqlalchemy.orm import Session

from app.models import Execution
from app.providers.llm.rule_based import RuleBasedProvider
from app.schemas.investigations import InvestigationReport
from app.services.anomaly.engine import evaluate
from app.services.investigation.context import load_context
from app.services.investigation.engine import build_report
from tests.factories import make_agent, make_execution, make_step
from tests.test_repeated_step import BLOCKED

ERROR = {"type": "RuntimeError", "message": "gave up", "stacktrace": None}
TIMEOUT = {"type": "TimeoutError", "message": "Execution timed out after 900 ms.", "stacktrace": None}
ASK = {"name": "kb", "type": "tool_call", "tool_name": "kb", "input": {"q": 1}}


def ended(session: Session, status: str, *steps: dict) -> Execution:
    error = {"failed": ERROR, "timed_out": TIMEOUT}.get(status)
    run = make_execution(
        session, make_agent(session), status=status, duration_ms=900, step_count=len(steps), error=error
    )
    for ordinal, values in enumerate(steps, 1):
        make_step(session, run, ordinal, **values)
    evaluate(session, run)
    return run


def report_on(session: Session, run: Execution) -> InvestigationReport:
    return build_report(load_context(session, run), RuleBasedProvider())[0]


@pytest.mark.parametrize(("status", "ended_as"), [("failed", "failed"), ("timed_out", "timed out")])
def test_a_run_that_ends_in_its_loop(db_session: Session, status: str, ended_as: str) -> None:
    run = ended(db_session, status, {"name": "plan"}, *[ASK] * 12)
    report = report_on(db_session, run)
    assert (report.root_cause.status, report.root_cause.signature) == ("confirmed", "stuck_in_loop")
    assert report.root_cause.statement == (
        f"The run was repeating kb when it {ended_as}: 12 times with the same input, from step 2 to step 13, "
        "with no new tool call in between."
    )
    facts = {fact.id: fact for fact in report.facts}
    cited = [facts[fact_id] for fact_id in report.hypotheses[0].supporting_fact_ids]
    assert [fact.statement.split()[0] for fact in cited] == ["When", "Anomaly"]
    assert (cited[0].evidence[0].observed, cited[0].evidence[0].excerpt) == (12, '{"q":1}')
    assert "may_repeat=True" in report.recommendations[0].action


def test_a_step_that_hung_in_the_loop_comes_second(db_session: Session) -> None:
    run = ended(db_session, "timed_out", *[ASK] * 12, {**ASK, "status": "running"})
    report = report_on(db_session, run)
    assert report.root_cause.signature == "stuck_in_loop"
    assert "Step 13 kb had not reported its end" in report.hypotheses[1].statement


def test_what_explains_the_failure_comes_first(db_session: Session) -> None:
    refused = {"type": "HTTPError", "message": "HTTP 503 from the server", "stacktrace": None}
    run = ended(db_session, "failed", *[{**ASK, "status": "failed", "error": refused}] * 12)
    report = report_on(db_session, run)
    assert report.root_cause.signature == "tool_http_error"
    assert "repeating kb" in report.hypotheses[1].statement


def test_a_tool_that_kept_failing_is_not_meant_to_be_repeated(db_session: Session) -> None:
    broken = {**ASK, "status": "failed", "error": {"type": "KeyError", "message": "'id'", "stacktrace": None}}
    report = report_on(db_session, ended(db_session, "timed_out", *[broken] * 12))
    assert report.root_cause.signature == "stuck_in_loop"
    assert "may_repeat" not in report.recommendations[0].action
    assert report.recommendations[0].rationale.endswith("The last of them failed with KeyError: 'id'.")


def test_a_loop_of_model_calls_has_no_advice_on_tools(db_session: Session) -> None:
    think = {"name": "think", "type": "llm_call", "input": {"prompt": "same"}}
    report = report_on(db_session, ended(db_session, "failed", *[think] * 10))
    assert report.root_cause.signature == "stuck_in_loop"
    assert "may_repeat" not in report.recommendations[0].action


@pytest.mark.parametrize(
    ("status", "steps"),
    [
        ("completed", [ASK] * 12),
        ("failed", [ASK] * 9),
        ("failed", [*[ASK] * 12, {**ASK, "input": {"q": 2}}]),
        ("failed", [*[ASK] * 12, {"name": "answer"}, {"name": "check"}]),
        ("failed", [{**ASK, "metadata_": {"may_repeat": True}}] * 12),
        ("failed", [{**ASK, "status": "failed", "error": BLOCKED}] * 12),
    ],
    ids=["completed", "too few", "called something new", "went on", "may_repeat", "blocked"],
)
def test_no_match(db_session: Session, status: str, steps: list[dict]) -> None:
    report = report_on(db_session, ended(db_session, status, *steps))
    assert "stuck_in_loop" not in str(report)
    assert not any("still repeating" in fact.statement for fact in report.facts)
