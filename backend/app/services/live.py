"""Live updates: a stream that says "something changed" and carries no data of its own.

Every frame is a snapshot of the run's cursors. The client fetches whatever a cursor says is newer, so
a frame that is lost costs nothing and polling the same snapshot is a complete fallback.

Whoever changes a run calls `announce`, which sends a Postgres notification when the change commits.
Each gateway has one connection that listens, and it wakes the streams of that run. A stream also
looks again every PING_INTERVAL, so a missed notification only makes an update late.
"""

import asyncio
import contextlib
import logging
import threading
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterator

import psycopg
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db import get_engine
from app.models import Event, Execution, Intervention, Participant, RunControl, ShareLink
from app.schemas.run_control import StreamHint
from app.timeutil import utcnow

logger = logging.getLogger("ghostwatch")

CHANNEL = "ghostwatch_run_changed"
RETRY_MS = 3000  # how long a browser waits before it reconnects
PING_INTERVAL = 15.0
MIN_INTERVAL = 0.25  # at most one frame in this time; changes in between are sent as one
RECONNECT_DELAY = 1.0


def announce(session: Session, execution_id: str) -> None:
    """Tell open streams that this run changed. Sent when the transaction commits, never before."""
    session.execute(select(func.pg_notify(CHANNEL, execution_id)))


def get_hint(session: Session, execution_id: str) -> StreamHint:
    """The run's cursors, read in one statement so that they belong together."""
    last_seq = select(func.max(Event.seq)).where(Event.execution_id == execution_id)
    last_ordinal = select(func.max(Intervention.ordinal)).where(Intervention.execution_id == execution_id)
    # Somebody loses control, or stops waiting for it, when their link ends or their browser takes a seat on
    # another one (control.still_seated). Neither raises the stored revision, and a link that expires is not
    # even a write. So the seats that ended are counted here. That count never goes down.
    ended = or_(
        ShareLink.revoked_at.is_not(None), ShareLink.expires_at <= utcnow(), Participant.left_at.is_not(None)
    )
    ended_seats = (
        select(func.count(Participant.id))
        .join(ShareLink, ShareLink.id == Participant.share_link_id)
        .where(ShareLink.execution_id == execution_id, ShareLink.role == "controller", ended)
    )
    status, state, revision, seats, seq, ordinal = session.execute(
        select(
            Execution.status,
            RunControl.state,
            RunControl.revision,
            ended_seats.scalar_subquery(),
            last_seq.scalar_subquery(),
            last_ordinal.scalar_subquery(),
        )
        .outerjoin(RunControl, RunControl.execution_id == Execution.id)
        .where(Execution.id == execution_id)
    ).one()
    return StreamHint(
        execution_id=execution_id,
        execution_status=status,
        last_seq=seq or 0,
        last_intervention_ordinal=ordinal or 0,
        control_revision=(revision or 0) + seats,
        control_state=state,
    )


class ChangeFeed:
    """One listening connection on a thread of its own, and the streams that are waiting for it."""

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._waiting: dict[str, set[asyncio.Event]] = defaultdict(set)  # only touched on the event loop
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._listen, name="ghostwatch-changes", daemon=True)
        self._thread.start()

    @contextlib.contextmanager
    def subscribe(self, execution_id: str) -> Iterator[asyncio.Event]:
        """An event that is set whenever this run may have changed."""
        changed = asyncio.Event()
        self._waiting[execution_id].add(changed)
        try:
            yield changed
        finally:
            self._waiting[execution_id].discard(changed)
            if not self._waiting[execution_id]:
                del self._waiting[execution_id]

    async def close(self) -> None:
        self._stop.set()
        await asyncio.to_thread(self._thread.join)

    def _listen(self) -> None:
        dsn = get_engine().url.set(drivername="postgresql").render_as_string(hide_password=False)
        while not self._stop.is_set():
            try:
                with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as connection:
                    connection.execute(f"LISTEN {CHANNEL}")
                    self._loop.call_soon_threadsafe(self._wake, None)  # for what changed before
                    while not self._stop.is_set():
                        for notification in connection.notifies(timeout=0.5):
                            self._loop.call_soon_threadsafe(self._wake, notification.payload)
            except psycopg.Error as exc:
                logger.warning("Live updates are late: not listening for changes (%s); retrying", exc)
                self._stop.wait(RECONNECT_DELAY)

    def _wake(self, execution_id: str | None) -> None:
        """Wake the streams of one run, or all of them when it is not known what changed."""
        if execution_id is not None:
            streams = self._waiting.get(execution_id, set())
        else:
            streams = {changed for waiting in self._waiting.values() for changed in waiting}
        for changed in streams:
            changed.set()


async def stream(
    feed: ChangeFeed, execution_id: str, look: Callable[[], StreamHint | None]
) -> AsyncIterator[str]:
    """The text/event-stream body. `look` reads the cursors, or returns None once access has ended.

    `look` runs on a worker thread with a database session of its own, so an open stream holds neither
    a thread nor a connection while nothing happens.
    """
    clock = asyncio.get_running_loop().time
    with feed.subscribe(execution_id) as changed:
        sent: StreamHint | None = None
        while True:
            changed.clear()  # before looking: a change that lands meanwhile must wake us again
            hint = await run_in_threadpool(look)
            if hint is None:
                yield _frame("revoked", "{}")
                return
            if sent is None:
                yield f"retry: {RETRY_MS}\n" + _frame("hello", hint.model_dump_json())
                ping_at = clock() + PING_INTERVAL
            if hint.execution_status != "running":
                yield _frame("end", hint.model_dump_json())
                return
            if sent is not None and hint != sent:
                yield _frame("changed", hint.model_dump_json())
                ping_at = clock() + PING_INTERVAL
            elif clock() >= ping_at:
                yield _frame("ping", hint.model_dump_json())  # an SSE comment would never reach the page
                ping_at = clock() + PING_INTERVAL
            sent = hint
            await asyncio.sleep(MIN_INTERVAL)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(changed.wait(), timeout=max(ping_at - clock(), 0))


def _frame(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"
