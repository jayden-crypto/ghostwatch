"""Ghostwatch SDK.

    import ghostwatch as gw

    gw.init(agent=gw.Agent(slug="research-assistant", name="Research Assistant"))

    @gw.tool
    def web_search(query: str) -> dict: ...

    with gw.execution(input={"question": q}) as run:
        with run.step("plan", type="reasoning") as step:
            step.output = {"queries": [q]}
        results = web_search(q)          # recorded as a tool_call step
        run.output = {"answer": ...}

Recording is fail-open: if Ghostwatch is down, slow or misconfigured, the agent runs exactly as it
would without the SDK. Exceptions raised by the agent are recorded and then re-raised unchanged.

The one exception is a run that opts in to human control:

    with gw.execution(input=..., controllable=True) as run:
        for text in run.instructions(): ...

People can pause it, resume it and send it instructions. A pause holds the agent at its next step,
tool call or LLM call. If the pause cannot be resolved (it runs past `max_pause_s`, or Ghostwatch is
unreachable for `unreachable_s`), the agent goes on, but tools with side effects raise
SideEffectBlocked until someone resumes the run.
"""

from __future__ import annotations

import atexit
import logging
import multiprocessing.util
import os
import threading
import time
import weakref
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ghostwatch import limits
from ghostwatch.client import NullTransport, Transport
from ghostwatch.control import SideEffectBlocked
from ghostwatch.execution import Execution, Step, after_fork_in_child, current_execution, to_json
from ghostwatch.limits import ToolLimitExceeded, max_calls, max_value
from ghostwatch.replay import RecordedCallError, ReplayNotPossible, SandboxRecordingMissing
from ghostwatch.tools import llm_call, tool
from ghostwatch.worker import ReplayWorker

__all__ = [
    "Agent",
    "Execution",
    "RecordedCallError",
    "ReplayNotPossible",
    "ReplayWorker",
    "SandboxRecordingMissing",
    "SideEffectBlocked",
    "Step",
    "ToolLimitExceeded",
    "current_execution",
    "execution",
    "flush",
    "init",
    "last_execution",
    "llm_call",
    "max_calls",
    "max_value",
    "tool",
]
__version__ = "0.1.0"

logger = logging.getLogger("ghostwatch")


@dataclass
class Agent:
    slug: str
    name: str
    description: str | None = None
    framework: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    # The tools that this agent may call. None: every tool. With the mode "observe" a call of any other tool runs
    # and is flagged. With "enforce" it raises ToolLimitExceeded. Both stay in the program, Ghostwatch doesn't get them.
    allowed_tools: Collection[str] | None = None
    allowed_tools_mode: str = "observe"

    def __post_init__(self) -> None:
        limits.checked_tools(self.allowed_tools)
        limits.checked_mode(self.allowed_tools_mode)

    def to_payload(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "name": self.name,
            "description": self.description,
            "framework": self.framework,
            "metadata": to_json(self.metadata),
        }


class _Sdk:
    def __init__(self) -> None:
        self.transport: Any = NullTransport()
        self.replaced: weakref.WeakSet[Any] = weakref.WeakSet()  # senders that may still have runs to finish
        self.clock: Callable[[], datetime] | None = None
        self.initialised = False
        self.last_execution: Execution | None = None
        self._warned: set[str] = set()
        self._lock = threading.Lock()
        self.starting = threading.Lock()

    def now(self) -> datetime:
        return self.clock() if self.clock is not None else datetime.now(timezone.utc)

    def senders(self) -> list[Any]:
        with self._lock:
            return [self.transport, *self.replaced]

    def warn_once(self, message: str) -> None:
        with self._lock:
            if message in self._warned:
                return
            self._warned.add(message)
        logger.warning("Ghostwatch: %s", message)


_sdk = _Sdk()
_flushes_at_the_end_of: int | None = None  # the id of the process that has been told to


def _after_fork_in_child() -> None:
    _sdk._lock = threading.Lock()
    _sdk.starting = threading.Lock()
    for sender in _sdk.senders():
        sender.start_over_in_child()
    after_fork_in_child()


if hasattr(os, "register_at_fork"):  # not on Windows, which can't fork
    os.register_at_fork(after_in_child=_after_fork_in_child)


def init(
    *,
    agent: Agent,
    api_url: str | None = None,
    api_key: str | None = None,
    flush_interval: float = 0.5,
    batch_size: int = 50,
    timeout: float = 5.0,
    clock: Callable[[], datetime] | None = None,
) -> None:
    """Configure the SDK. Makes no network call: the agent is registered when its first run is sent.

    `api_url` and `api_key` default to the GHOSTWATCH_API_URL and GHOSTWATCH_API_KEY environment
    variables. `clock` replaces the wall clock for event timestamps (used to seed backdated history).
    """
    api_url = api_url or os.environ.get("GHOSTWATCH_API_URL", "http://localhost:8000/api/v1")
    api_key = api_key or os.environ.get("GHOSTWATCH_API_KEY", "")
    with _sdk.starting:
        transport = Transport(
            api_url, api_key, agent, flush_interval=flush_interval, batch_size=batch_size, timeout=timeout
        )
        if transport.settings != _sdk.transport.settings:  # some programs call this for every job
            with _sdk._lock:
                replaced, _sdk.transport = _sdk.transport, transport
                _sdk.replaced.add(replaced)
            replaced.close()
    limits.program_agent = agent
    _sdk.clock = clock
    _sdk.initialised = True
    if not api_key:
        _sdk.warn_once("no API key configured (GHOSTWATCH_API_KEY); Ghostwatch will reject the events")
    _flush_when_this_process_ends()


def _flush_when_this_process_ends() -> None:
    global _flushes_at_the_end_of
    if _flushes_at_the_end_of == os.getpid():
        return
    if multiprocessing.parent_process() is None:
        atexit.register(_flush_at_exit)
    else:  # a child of `multiprocessing` may end without `atexit`, but not without this
        multiprocessing.util.Finalize(None, _flush_at_exit, exitpriority=0)
    # A child that is forked from here starts with neither of them.
    multiprocessing.util.register_after_fork(_sdk, lambda _: _flush_when_this_process_ends())
    _flushes_at_the_end_of = os.getpid()


def execution(
    *,
    input: Any = None,
    config: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    replay_of: str | None = None,
    replay_id: str | None = None,
    controllable: bool = False,
    max_pause_s: float = 600.0,
    unreachable_s: float = 30.0,
) -> Execution:
    """Start recording one run: `with ghostwatch.execution(input=...) as run:`.

    The run appears in Ghostwatch at once. One that then sends nothing for `config.timeout_ms` (default
    300000) is timed out, also while it is still loading: put slow loading before the `with`, or raise it.

    `config={"limits": {"max_steps": 40, "max_tokens": 50_000, "max_duration_ms": 60_000}}` declares ceilings
    for the run, any of the three. Going over one is flagged in Ghostwatch, also while the run goes on.
    It does not stop the agent.
    `controllable=True` lets people pause and resume the run and send it instructions while it runs.
    It needs a server with run control (contract v1.3): an older one refuses to record the run.
    `max_pause_s` is how long one pause may hold the agent in total, and `unreachable_s` how long a
    paused agent waits for a Ghostwatch it cannot reach. After either limit the agent goes on, and
    tools with side effects raise SideEffectBlocked until someone resumes the run. A replay is never
    controllable.
    """
    if not _sdk.initialised:
        _sdk.warn_once("execution() used before init(); the agent runs normally but nothing is recorded")
    return Execution(
        _sdk,
        input=input,
        config=config,
        tags=tags,
        replay_of=replay_of,
        replay_id=replay_id,
        controllable=controllable,
        max_pause_s=max_pause_s,
        unreachable_s=unreachable_s,
    )


def last_execution() -> Execution | None:
    """The execution most recently entered in this process (its `id` is set once it has been sent)."""
    return _sdk.last_execution


def flush(timeout: float = 5.0) -> bool:
    """Send everything recorded so far, waiting at most `timeout` seconds.

    True if nothing is waiting any more. What Ghostwatch refuses is dropped with a warning, not kept.
    """
    deadline = time.monotonic() + timeout
    try:
        return all([sender.flush(max(deadline - time.monotonic(), 0)) for sender in _sdk.senders()])
    except Exception:
        _sdk.warn_once("flush failed; the agent continues")
        return False


def _flush_at_exit() -> None:
    if not flush(timeout=5.0):
        logger.warning(
            "Ghostwatch: %d event(s) could not be sent before exit",
            sum(sender.pending_count() for sender in _sdk.senders()),
        )
