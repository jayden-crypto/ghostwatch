"""What an agent still sends after the sweeper has timed its run out: stored, and never mistaken for a duplicate."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Event, Execution, Investigation, Step
from app.providers.llm.rule_based import RuleBasedProvider
from app.schemas.investigations import InvestigationReport
from app.services import ingest
from app.services.investigation.context import load_context
from app.services.investigation.engine import build_report
from tests import events as ev
from tests.events import new_step_id, post_events
from tests.factories import (
    T0,
    make_agent,
    make_controllable_execution,
    make_execution,
    make_intervention,
    make_participant,
    make_share_link,
)
from tests.test_repeat_investigations import Runs, call, step_events

NOW = T0 + timedelta(minutes=10)


def time_out(session: Session, run: Execution) -> None:
    run.last_event_at = NOW - timedelta(minutes=6)
    session.flush()
    assert ingest.time_out_if_stale(session, run.id, NOW) is True


def stored(session: Session, run: Execution) -> list[tuple]:
    columns = (Event.seq, Event.type, Event.id, Event.payload, Event.received_at)
    return [
        tuple(row)
        for row in session.execute(select(*columns).where(Event.execution_id == run.id).order_by(Event.seq))
    ]


def numbers(session: Session, run: Execution) -> list[tuple[int, str]]:
    return [row[:2] for row in stored(session, run)]


def investigations(session: Session, run: Execution) -> list[Investigation]:
    return list(session.scalars(select(Investigation).where(Investigation.execution_id == run.id)))


def report_on(session: Session, run: Execution) -> InvestigationReport:
    return build_report(load_context(session, run), RuleBasedProvider())[0]


@pytest.fixture
def slow(db_client: TestClient, db_session: Session, auth: dict) -> tuple[Execution, str]:
    """A run that was timed out during its only step. Its timeout has seq 2, which the SDK uses next."""
    run = make_execution(db_session, make_agent(db_session), started_at=T0)
    step = new_step_id()
    post_events(db_client, auth, run.id, [ev.step_started(1, step, 100, name="export")])
    time_out(db_session, run)
    return run, step


def test_late_events_get_the_numbers_after_the_timeout(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str]
) -> None:
    run, step = slow
    before = stored(db_session, run)
    batch = [ev.step_completed(2, step, 700_000), ev.execution_completed(3, 700_100)]

    first = post_events(db_client, auth, run.id, batch)
    assert (first.status_code, first.json()) == (
        202,
        {"accepted": 2, "duplicates": 0, "execution_status": "timed_out"},
    )
    again = post_events(db_client, auth, run.id, batch).json()
    assert (again["accepted"], again["duplicates"]) == (0, 2)

    after = stored(db_session, run)
    assert after[:2] == before  # nothing that was stored has changed
    assert [row[:2] for row in after] == [
        (1, "step.started"),
        (2, "execution.timed_out"),
        (3, "step.completed"),
        (4, "execution.completed"),
    ]
    # Somebody who has read up to the timeout finds the rest after it.
    page = db_client.get(f"/api/v1/executions/{run.id}/events").json()["items"]
    assert [event["seq"] for event in page] == [1, 2, 3, 4]


def test_a_resent_batch_across_the_timeout_keeps_what_is_new(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str]
) -> None:
    run, step = slow
    batch = [ev.step_started(1, step, 100, name="export"), ev.log(2, 200), ev.step_completed(3, step, 300)]
    answer = post_events(db_client, auth, run.id, batch).json()
    assert (answer["accepted"], answer["duplicates"]) == (2, 1)
    assert [seq for seq, _ in numbers(db_session, run)] == [1, 2, 3, 4]


def test_the_run_stays_as_it_ended_and_its_steps_go_on(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str]
) -> None:
    run, step = slow
    names = (
        "status",
        "ended_at",
        "duration_ms",
        "error",
        "output",
        "tokens_input",
        "tokens_output",
        "cost_usd",
    )
    before = [getattr(run, name) for name in names]
    later = new_step_id()
    events = [
        ev.step_completed(2, step, 700_000, output={"rows": 3}, tokens_input=5, tokens_output=7),
        ev.step_started(3, later, 700_100, name="send"),
        ev.step_failed(4, later, 700_200),
        ev.execution_completed(5, 700_300, output={"done": True}),
    ]
    assert post_events(db_client, auth, run.id, events).status_code == 202
    db_session.refresh(run)
    assert [getattr(run, name) for name in names] == before

    trace = db_client.get(f"/api/v1/executions/{run.id}/trace").json()
    assert [(s["ordinal"], s["name"], s["status"]) for s in trace["steps"]] == [
        (1, "export", "completed"),
        (2, "send", "failed"),
    ]
    assert trace["steps"][0]["output"] == {"rows": 3}
    assert trace["execution"]["step_count"] == 2
    assert [anomaly["type"] for anomaly in trace["anomalies"]] == ["stale_execution"]


def test_it_is_investigated_again_once_when_the_agent_is_done(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str]
) -> None:
    run, step = slow
    assert len(investigations(db_session, run)) == 1
    post_events(db_client, auth, run.id, [ev.step_completed(2, step, 700_000)])
    post_events(db_client, auth, run.id, [ev.log(3, 700_100)])
    assert len(investigations(db_session, run)) == 1  # not for every batch
    end = [ev.execution_completed(4, 700_200)]
    post_events(db_client, auth, run.id, end)
    post_events(db_client, auth, run.id, end)
    rows = investigations(db_session, run)
    assert [row.trigger for row in rows] == ["auto_failure", "auto_failure"]


@pytest.mark.parametrize("in_one_batch", [True, False])
def test_after_the_agents_own_end_only_logs_are_taken(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str], in_one_batch: bool
) -> None:
    run, step = slow
    end, late_step = ev.execution_completed(2, 700_000), ev.step_completed(3, step, 700_100)
    if in_one_batch:
        refused = post_events(db_client, auth, run.id, [end, late_step])
    else:
        assert post_events(db_client, auth, run.id, [end]).status_code == 202
        refused = post_events(db_client, auth, run.id, [late_step])
    assert refused.status_code == 409
    # The number is the one that the agent sent.
    assert refused.json()["error"]["details"] == {"execution_status": "timed_out", "rejected_seq": 3}
    assert len(numbers(db_session, run)) == (2 if in_one_batch else 3)
    if not in_one_batch:
        assert post_events(db_client, auth, run.id, [ev.log(3, 700_200)]).json()["accepted"] == 1


def test_the_usual_rules_for_steps_still_hold(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str]
) -> None:
    run, step = slow
    unknown = post_events(db_client, auth, run.id, [ev.step_completed(2, new_step_id(), 700_000)])
    twice = [ev.step_completed(2, step, 700_000), ev.step_completed(3, step, 700_100)]
    assert (unknown.status_code, post_events(db_client, auth, run.id, twice).status_code) == (422, 422)
    assert len(numbers(db_session, run)) == 2


@pytest.mark.parametrize("ending", [ev.execution_completed, ev.execution_failed, ev.execution_timed_out])
def test_a_run_that_its_own_agent_ended_takes_only_logs(
    db_client: TestClient, db_session: Session, auth: dict, ending: object
) -> None:
    run, step = make_execution(db_session, make_agent(db_session), started_at=T0), new_step_id()
    post_events(db_client, auth, run.id, [ev.step_started(1, step, 100), ending(2, 200)])
    refused = post_events(db_client, auth, run.id, [ev.step_completed(3, step, 300)])
    assert (refused.status_code, refused.json()["error"]["details"]["rejected_seq"]) == (409, 3)
    assert post_events(db_client, auth, run.id, [ev.log(3, 300)]).json()["accepted"] == 1
    assert [seq for seq, _ in numbers(db_session, run)] == [1, 2, 3]


def test_an_agent_cannot_pass_its_own_timeout_off_as_ghostwatchs(
    db_client: TestClient, db_session: Session, auth: dict
) -> None:
    run = make_execution(db_session, make_agent(db_session), started_at=T0)
    claimed = {**ev.execution_timed_out(1, 100), "payload": {"ended_by": "ghostwatch"}}
    assert post_events(db_client, auth, run.id, [claimed]).status_code == 422


def test_a_timeout_from_before_late_events_were_kept(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str]
) -> None:
    """Such a run may hold later log lines on the numbers that late events would get. It goes on refusing."""
    run, step = slow
    db_session.scalar(select(Event).where(Event.execution_id == run.id, Event.seq == 2)).payload = {}
    db_session.flush()
    refused = post_events(db_client, auth, run.id, [ev.step_completed(2, step, 700_000)])
    assert (refused.status_code, refused.json()["error"]["details"]["rejected_seq"]) == (409, 2)


def test_what_a_controlled_agent_did_during_an_outage_is_kept_but_moves_no_controls(
    db_client: TestClient, db_session: Session, auth: dict
) -> None:
    run = make_controllable_execution(db_session, started_at=T0)
    person = make_participant(db_session, make_share_link(db_session, run, role="controller"))
    pause = make_intervention(db_session, run, person, action="pause")
    step = new_step_id()
    post_events(db_client, auth, run.id, [ev.step_started(1, step, 100)])
    time_out(db_session, run)
    control = db_client.get(f"/api/v1/executions/{run.id}/control", headers=auth).json()
    assert pause.status == "not_applied"

    held_back = [
        ev.step_completed(2, step, 200),
        ev.control_paused(3, pause.id, 300),
        ev.execution_completed(4, 900_000),
    ]
    answer = post_events(db_client, auth, run.id, held_back)
    assert (answer.status_code, answer.json()["accepted"]) == (202, 3)
    assert numbers(db_session, run)[2:] == [
        (3, "step.completed"),
        (4, "control.paused"),
        (5, "execution.completed"),
    ]
    db_session.refresh(pause)
    assert (pause.status, pause.confirmed_by_seq) == ("not_applied", None)
    assert db_client.get(f"/api/v1/executions/{run.id}/control", headers=auth).json() == control


# The investigation


def test_the_report_says_that_the_step_was_only_slow(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str]
) -> None:
    run, step = slow
    first = report_on(db_session, run)
    later = new_step_id()
    events = [
        ev.step_completed(2, step, 700_100),
        ev.step_started(3, later, 700_200, name="send"),
        ev.step_completed(4, later, 700_300),
        ev.execution_completed(5, 700_400),
    ]
    post_events(db_client, auth, run.id, events)
    second = report_on(db_session, run)

    # What was true at the timeout still is, in the same words.
    assert second.summary == first.summary
    assert second.root_cause == first.root_cause
    assert (
        second.root_cause.statement == "Step 1 export had not reported its end when the execution timed out."
    )
    assert second.failing_step_id == step
    assert [fact.statement for fact in second.facts][: len(first.facts)] == [f.statement for f in first.facts]
    # And what came afterwards is one more fact.
    (late,) = second.facts[len(first.facts) :]
    assert late.statement == (
        "Ghostwatch received 4 more events from the agent after the timeout. "
        "Step 1 export completed, 700000 ms after it had started. 1 more step started. "
        "The agent reported the run as completed."
    )
    assert {item.kind for item in late.evidence} == {"event"}
    assert late.id in second.hypotheses[0].supporting_fact_ids
    assert "So it was not stuck" in second.recommendations[0].rationale
    # The step itself does show how it went.
    assert db_session.get(Step, step).status == "completed"


def test_a_late_failure_and_a_run_without_an_end(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str]
) -> None:
    run, step = slow
    post_events(db_client, auth, run.id, [ev.step_failed(2, step, 700_100)])
    report = report_on(db_session, run)
    late = report.facts[-1].statement
    assert "Step 1 export failed with " in late and ", 700000 ms after it had started." in late
    assert late.endswith("The agent has not reported an end of the run.")
    assert report.failing_step_id == step
    # It may have been stuck until a timeout of its own ended it.
    assert "stuck" not in report.recommendations[0].rationale
    assert report.recommendations[0].action.startswith("Find out why export failed: ")


def test_a_step_that_never_came_back_may_still_be_stuck(
    db_client: TestClient, db_session: Session, auth: dict, slow: tuple[Execution, str]
) -> None:
    run, _ = slow
    post_events(db_client, auth, run.id, [ev.log(2, 700_100)])
    report = report_on(db_session, run)
    assert "1 more event from the agent" in report.facts[-1].statement
    assert report.recommendations[0].rationale.endswith("whether it was stuck or only slow.")


def test_steps_after_the_timeout_do_not_change_what_the_run_was_repeating(
    db_client: TestClient, db_session: Session, auth: dict
) -> None:
    run = make_execution(db_session, make_agent(db_session), started_at=T0)
    call = {"name": "kb", "step_type": "tool_call", "tool_name": "kb"}
    steps = [new_step_id() for _ in range(13)]
    events = []
    for number, step in enumerate(steps):
        events.append(ev.step_started(2 * number + 1, step, number, input={"q": 1}, **call))
        events.append(ev.step_completed(2 * number + 2, step, number))
    post_events(db_client, auth, run.id, events[:-1])  # the last one is still running
    time_out(db_session, run)
    first = report_on(db_session, run)
    assert (first.root_cause.signature, "12 times" in first.root_cause.statement) == ("stuck_in_loop", True)

    other = new_step_id()
    late = [events[-1], ev.step_started(27, other, 700_000, input={"q": 2}, **call)]
    assert post_events(db_client, auth, run.id, late).status_code == 202
    assert report_on(db_session, run).root_cause == first.root_cause


@pytest.mark.parametrize(
    ("before", "late"),
    [
        (call("a", 3, fails=True), call("b", 3, fails=True)),
        (call("a", 12, input_={"q": 1}), call("b", 12, input_={"q": 1})),
    ],
    ids=["failing tool", "repeated step"],
)
@pytest.mark.parametrize("ends", [False, True])
def test_a_problem_that_only_came_after_the_timeout_is_new_in_the_next_run(
    db_client: TestClient, db_session: Session, auth: dict, before: list[dict], late: list[dict], ends: bool
) -> None:
    """The anomalies of the run that was timed out don't know of it, so nobody has been told."""
    agent = make_agent(db_session)
    run = make_execution(db_session, agent, started_at=T0)
    post_events(db_client, auth, run.id, step_events(before))
    time_out(db_session, run)
    events = step_events(late, first_seq=len(before) * 2 + 1)
    if ends:
        events.append(ev.execution_completed(len(before) * 2 + len(events) + 1, 100))
    assert post_events(db_client, auth, run.id, events).json()["accepted"] == len(events)

    runs = Runs(db_client, db_session, auth, agent)
    assert not runs.investigated(before)
    assert runs.investigated(late)
