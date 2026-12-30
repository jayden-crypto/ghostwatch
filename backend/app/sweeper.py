"""The sweeper looks at running executions every few seconds, for what no event would tell us.

- One that stopped sending events is timed out, not left running forever (`stale_execution`): status
  `running` with no event received for `config.timeout_ms` (default 300000). While a paused run is held at
  a checkpoint, its SDK's command polls count as signs of life too.
- One that keeps going is checked with the rules that can already be sure (`LIVE_RULES`), so that an agent
  stuck in a loop is flagged while it is stuck.

It also ends a replay whose worker took it and then never started its run.

When the backend is stopping, a pass leaves what it hasn't got to for the next start (`stopping`).
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import new_session, session_scope
from app.models import Execution, Replay, RunControl
from app.services import ingest
from app.services.anomaly import engine as anomaly_engine
from app.services.control import last_sign_of_life
from app.services.investigation import engine as investigation_engine
from app.timeutil import milliseconds_between, utcnow

logger = logging.getLogger("ghostwatch")

Stopping = Callable[[], bool]  # whether the backend is stopping

REPLAY_START_MINUTES = 5  # a worker opens the run right after it takes a replay, unless the agent loads first


def sweep_stale_executions(
    session: Session, now: datetime | None = None, stopping: Stopping = lambda: False
) -> int:
    """One pass over the running executions. Returns how many were timed out."""
    now = now or utcnow()
    running = session.execute(
        select(
            Execution.id,
            Execution.config,
            Execution.last_event_at,
            RunControl.held_since,
            RunControl.sdk_last_poll_at,
        )
        .outerjoin(RunControl, RunControl.execution_id == Execution.id)
        .where(Execution.status == "running")
    ).all()
    timed_out = 0
    for execution_id, config, *signs in running:
        if stopping():
            break
        if milliseconds_between(last_sign_of_life(*signs), now) < ingest.stale_timeout_ms(config):
            continue
        try:
            if ingest.time_out_if_stale(session, execution_id, now):
                timed_out += 1
                logger.info("Sweeper timed out stale execution %s", execution_id)
        except Exception:
            # One bad execution must not stop the others from being swept. Its own savepoint has
            # already been rolled back by time_out_if_stale.
            logger.exception("Sweeper could not time out execution %s", execution_id)
    return timed_out


def check_running_executions(
    session: Session, checked: dict[str, datetime] | None = None, stopping: Stopping = lambda: False
) -> int:
    """Run the live rules on every running execution. Returns how many anomalies were raised.

    `checked` remembers the last event each one was checked with, from one pass to the next. One that has sent
    nothing since is left out. Only a change in the agent's other runs could show something new in it, and all
    rules are run again when it ends.
    """
    checked = {} if checked is None else checked
    running = {
        execution_id: last_event_at
        for execution_id, last_event_at in session.execute(
            select(Execution.id, Execution.last_event_at).where(Execution.status == "running")
        )
    }
    for ended in checked.keys() - running.keys():
        del checked[ended]
    raised = 0
    for execution_id, last_event_at in running.items():
        if stopping():
            break
        if checked.get(execution_id) == last_event_at:
            continue
        try:
            for anomaly in anomaly_engine.evaluate_running(session, execution_id):
                raised += 1
                logger.info("Raised %s on running execution %s", anomaly.type, execution_id)
            checked[execution_id] = last_event_at
        except Exception:
            logger.exception("Sweeper could not check running execution %s", execution_id)
            session.rollback()
    return raised


def end_replays_that_never_started(session: Session, now: datetime | None = None) -> int:
    """Returns how many. One that starts after all goes on as usual (`executions._claimed_replay`)."""
    now = now or utcnow()
    message = (
        f"A worker took this replay, but no run started within {REPLAY_START_MINUTES} minutes. The worker may "
        "have been stopped, or the agent did not open a run."
    )
    ended = session.scalars(
        update(Replay)
        .where(
            Replay.status == "claimed",
            Replay.replay_execution_id.is_(None),
            Replay.claimed_at <= now - timedelta(minutes=REPLAY_START_MINUTES),
        )
        .values(
            status="failed",
            completed_at=now,
            error={"type": "ReplayNotStarted", "message": message, "stacktrace": None},
        )
        .returning(Replay.id)
    ).all()
    session.commit()
    return len(ended)


_checked: dict[str, datetime] = {}  # for check_running_executions


def _sweep_once(stopping: Stopping) -> None:
    with new_session() as session:
        sweep_stale_executions(session, stopping=stopping)
        check_running_executions(session, _checked, stopping)
        end_replays_that_never_started(session)
    # Timing an execution out queues its investigation. Running queued ones here also picks up any
    # that were queued just before a restart.
    investigation_engine.run_queued(session_scope, stopping)


async def run_sweeper(
    interval_seconds: float, stop: asyncio.Event, sweep: Callable[[Stopping], None] = _sweep_once
) -> None:
    """Wait `interval_seconds`, sweep, repeat, until `stop` is set. A failed pass is logged, not fatal.

    It waits before the first sweep because no run could report anything while the backend was down.
    After a restart that wait gives a run that is still alive the time to reconnect.
    """
    while True:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        if stop.is_set():
            return
        try:
            await asyncio.to_thread(sweep, stop.is_set)
        except Exception:
            logger.exception("Stale-execution sweep failed; retrying in %s s", interval_seconds)
