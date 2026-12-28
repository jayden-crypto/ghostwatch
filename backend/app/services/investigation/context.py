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


@dataclass(frozen=True)
class InvestigationContext:
    execution: Execution
    steps: Sequence[Step]  # sorted by ordinal
    anomalies: Sequence[Anomaly]
    baseline: Baseline
    agent_slug: str
    uncounted: UncountedTime = NOTHING_UNCOUNTED
    # What people asked of the run, oldest first, each with the name that person typed when they joined.
    interventions: Sequence[tuple[Intervention, str]] = ()
    loop: Repeat | None = None  # what the run was still repeating when it failed or timed out


def _load_loop(session: Session, execution: Execution) -> Repeat | None:
    if execution.status not in ("failed", "timed_out"):
        return None
    repeat = load_repeat_at_end(session, execution.id)
    return repeat if repeat is not None and repeat.count >= REPEATED_STEP_LIMIT else None


def load_context(session: Session, execution: Execution) -> InvestigationContext:
    return InvestigationContext(
        execution=execution,
        steps=session.scalars(
            select(Step).where(Step.execution_id == execution.id).order_by(Step.ordinal)
        ).all(),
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
        loop=_load_loop(session, execution),
    )
