"""What an investigation looks at, loaded once: the execution, its steps, anomalies, baseline and interventions."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Agent, Anomaly, Execution, Intervention, Participant, Step
from app.services.anomaly.baseline import (
    NOTHING_UNCOUNTED,
    Baseline,
    UncountedTime,
    load_baseline,
    load_uncounted_time,
)
from app.services.anomaly.repeats import Repeat, load_repeat_at_end
from app.services.anomaly.thresholds import REPEATED_STEP_LIMIT
from app.services.late_events import LateReport, count_missing_events, load_late_report


@dataclass(frozen=True)
class InvestigationContext:
    execution: Execution
    steps: Sequence[Step]  # sorted by ordinal. For a run that the sweeper timed out: as they were then
    anomalies: Sequence[Anomaly]
    baseline: Baseline
    agent_slug: str
    uncounted: UncountedTime = NOTHING_UNCOUNTED
    # What people asked of the run, oldest first, each with the name that person typed when they joined.
    interventions: Sequence[tuple[Intervention, str]] = ()
    loop: Repeat | None = None  # what the run was still repeating when it failed or timed out
    late: LateReport | None = None  # what the agent sent after the sweeper had timed the run out
    missing_events: int = 0  # that never arrived, although later ones did


def _load_loop(session: Session, execution: Execution, late: LateReport | None) -> Repeat | None:
    if execution.status not in ("failed", "timed_out"):
        return None
    repeat = load_repeat_at_end(
        session,
        execution.id,
        started_late=late.started if late else (),
        ended_late=late.ended if late else (),
    )
    if repeat is None or repeat.count < REPEATED_STEP_LIMIT or repeat.last_answer_is_new:
        return None  # it may well have been asking how far something is
    return repeat


def load_context(session: Session, execution: Execution) -> InvestigationContext:
    steps = session.scalars(
        select(Step).where(Step.execution_id == execution.id).order_by(Step.ordinal)
    ).all()
    late = load_late_report(session, execution, steps)
    return InvestigationContext(
        execution=execution,
        steps=late.steps_at_timeout(steps) if late else steps,
        anomalies=session.scalars(
            select(Anomaly)
            .where(Anomaly.execution_id == execution.id)
            .order_by(Anomaly.detected_at, Anomaly.id)
        ).all(),
        baseline=load_baseline(session, execution),
        agent_slug=session.scalar(select(Agent.slug).where(Agent.id == execution.agent_id)),
        uncounted=load_uncounted_time(session, execution),
        interventions=session.execute(
            select(Intervention, Participant.display_name)
            .join(Participant, Participant.id == Intervention.participant_id)
            .where(Intervention.execution_id == execution.id)
            .order_by(Intervention.ordinal)
        ).all(),
        loop=_load_loop(session, execution, late),
        late=late,
        missing_events=count_missing_events(session, execution.id),
    )
