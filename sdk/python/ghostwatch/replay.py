"""Replaying a recorded execution: what is served from the recording, what runs, and what is blocked.

Sandbox rule (API contract §10):
- A tool or LLM call the original execution recorded returns its recorded output (or raises its
  recorded error). The function is not called. Which recording a call gets: see `ReplaySession.resolve`.
- A call the original never made, or that never ended there, runs for real only if it is an LLM call or a tool declared
  `side_effects=False`. Any other tool is never called; its step fails with SandboxRecordingMissing.
  A tool that does not declare `side_effects` counts as having them.

Every step of a replay carries `metadata.replay_source`: "recorded", "executed" or "blocked".

The first execution that the agent's handler opens is the replay. One that is opened in a thread without the
handler's context (`asyncio.to_thread` passes it on, a `ThreadPoolExecutor` does not) is never taken for the
replay, because it could be a live agent's in the same program.

A tool that may have side effects is also blocked when it is called outside the replay's execution, in whichever
thread, while any sandbox replay runs in this program, and in processes that are started meanwhile. A process
that was already there before the replay, such as a worker of a long-lived pool, is not covered.

The sandbox controls calls made through `@ghostwatch.tool` and `@ghostwatch.llm_call`. Anything an
agent does outside those decorators runs as ordinary code in every mode, so side effects belong
inside a decorated tool.
"""

from __future__ import annotations

import ast
import builtins
import contextlib
import contextvars
import inspect
import json
import multiprocessing
import os
import re
import threading
from collections import defaultdict
from collections.abc import Callable, Iterator
from typing import Any

from ghostwatch.control import SideEffectBlocked
from ghostwatch.limits import ToolLimitExceeded

RECORDED = "recorded"
EXECUTED = "executed"
BLOCKED = "blocked"


class SandboxRecordingMissing(Exception):
    """A sandbox replay reached a tool call it may not run and has no recording for."""


class RecordedCallError(Exception):
    """A recorded failure whose original exception class could not be found in the agent's code."""


class ReplayNotPossible(Exception):
    """The replay cannot be run faithfully, so it is failed with this error instead of guessed at."""


def _is_truncated(value: Any) -> bool:
    return isinstance(value, dict) and value.get("_truncated") is True


def _comparable(value: Any) -> Any:
    """An input without the addresses in texts such as "<Shop object at 0x10>", which differ in each run."""
    return json.loads(re.sub(r" at 0x[0-9a-fA-F]+", "", json.dumps(value)))


class ReplaySession:
    """One claimed replay: its mode and the original execution's recorded calls."""

    def __init__(self, claim: dict[str, Any]) -> None:
        replay, bundle = claim["replay"], claim["bundle"]
        self.replay_id: str = replay["id"]
        self.mode: str = replay["mode"]
        self.side_effects_authorized: bool = replay["side_effects_authorized"]
        self.original: dict[str, Any] = bundle["original_execution"]
        self.started = False  # set when an execution has been opened for this replay
        self._lock = threading.Lock()
        self._next: dict[tuple[str, str], int] = defaultdict(int)
        # By the call's number among those of the same name. One that never ended is missing.
        self._recordings: dict[tuple[str, str], dict[int, dict[str, Any]]] = defaultdict(dict)
        self._inputs: dict[tuple[str, str], dict[int, Any]] = defaultdict(dict)  # of those not used yet
        for call in bundle["recorded_calls"]:
            name = call["tool_name"] or call["step_name"]
            key = (call["step_type"], name)
            self._recordings[key][call["occurrence"]] = call
            self._inputs[key][call["occurrence"]] = _comparable(call.get("input"))

    def unlock_in_child(self) -> None:
        """This process is a fork: the lock may be a copy of a held one."""
        self._lock = threading.Lock()

    def problem(self) -> str | None:
        """Why this replay must not be run at all, or None."""
        if self.mode == "live" and not self.side_effects_authorized:
            return "a live replay needs side-effect authorization, and this one does not have it"
        if _is_truncated(self.original["input"]):
            return "the original input was larger than 64 KB and only a preview of it was stored"
        return None

    def resolve(
        self, step_type: str, name: str, call_input: Any, *, safe: bool, yields: bool = False
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        """Decide how the next call of `name` is handled: (replay_source, recording, why blocked).

        It gets the first unused recording of a call with the same input, because calls that run in parallel start
        in another order each time. If there is none, it gets the recording with its own number, unless that is used.
        `call_input` is the input as it is sent to Ghostwatch.
        `safe` is True for an LLM call and for a tool declared `side_effects=False`. `yields` is True for a
        generator function: of what it returns, only a text like "<generator object ...>" was recorded.
        """
        if self.mode == "live":
            return EXECUTED, None, None
        key = (step_type, name)
        wanted = _comparable(call_input)
        recordings = self._recordings.get(key, {})
        with self._lock:
            self._next[key] += 1
            number = self._next[key]
            unused = self._inputs.get(key, {})
            if not _is_truncated(wanted):  # only the beginning of it is known
                number = min((n for n, recorded in unused.items() if recorded == wanted), default=number)
            recording = recordings[number] if number in unused else None
            unused.pop(number, None)
        if recording is not None:
            if recording["error"] is None and _is_truncated(recording["output"]):
                reason = (
                    f"the recorded output of {name} (call {number}) was larger than 64 KB and only a "
                    "preview of it was stored, so it cannot be served"
                )
                return BLOCKED, None, reason
            if yields:
                reason = (
                    f"{name} yields its results one by one, which Ghostwatch does not record, so call {number} "
                    "cannot be served. Decorate a function that returns the whole result instead"
                )
                return BLOCKED, None, reason
            return RECORDED, recording, None
        if safe:
            return EXECUTED, None, None
        reason = (
            f"{name} has no recording for call {number} (the original execution has {len(recordings)}) "
            "and is not declared side_effects=False, so it is not run in a sandbox replay"
        )
        if number in recordings:
            reason = (
                f"the original execution has no call of {name} with this input, the recording of call {number} went "
                "to another call, and it is not declared side_effects=False, so it is not run in a sandbox replay"
            )
        return BLOCKED, None, reason


def recorded_exception(error: dict[str, Any], function: Callable[..., Any]) -> BaseException:
    """Rebuild the exception a recorded call raised, as the same class when the agent's code has it.

    The class is looked up by name where the decorated function lives and among the builtins, so an
    agent's own `except RateLimited:` still catches it. If it cannot be found, the error is raised
    as a RecordedCallError subclass carrying the original class name.
    """
    name, message = error["type"], error["message"]
    # Unwrapped first: a decorated function's own globals are the decorator's module, not the agent's.
    module_names = getattr(inspect.unwrap(function), "__globals__", {})
    own = {
        kind.__name__: kind for kind in (SideEffectBlocked, ToolLimitExceeded)
    }  # an agent has them as ghostwatch.…
    found = module_names.get(name) or own.get(name) or getattr(builtins, name, None)
    if isinstance(found, type) and issubclass(found, Exception):
        argument: Any = message
        if issubclass(found, KeyError):
            # str(KeyError("results")) is "'results'": undo that so the key is not quoted twice.
            with contextlib.suppress(ValueError, SyntaxError):
                argument = ast.literal_eval(message)
        with contextlib.suppress(Exception):
            return found(argument)
    return type(name, (RecordedCallError,), {})(message)


_pending: contextvars.ContextVar[ReplaySession | None] = contextvars.ContextVar(
    "ghostwatch_replay", default=None
)
_lock = threading.Lock()
_active: list[ReplaySession] = []  # every replay that runs in this program now
_marked_before = False  # whether this process was in a sandbox before the first of them

# Set while a sandbox replay runs. Threads start without the context, so they look here, and so do the processes
# that are started meanwhile.
SANDBOX_VARIABLE = "GHOSTWATCH_IN_SANDBOX"


def unlock_sandbox_in_child() -> None:
    """A lock that another thread held is locked for good here. The replays stay in the list: their sandbox goes on."""
    global _lock
    _lock = threading.Lock()


class _Mark:
    """Whether this process is in a sandbox now. `multiprocessing` copies it into each `Process` when that is built, and
    pickles it when the process starts. So the child gets the state of that moment, as a plain bool."""

    def __reduce__(self) -> tuple[type[bool], tuple[bool]]:
        return bool, (_sandboxed,)


_mark = _Mark()


def _process_config() -> dict[str, Any]:
    """What `multiprocessing` hands on to each child. A "forkserver" child has the environment of a helper process
    that can be older than the replay, so the variable alone would not reach it."""
    return getattr(multiprocessing.current_process(), "_config", {})


def _marked() -> bool:
    mark = _process_config().get(SANDBOX_VARIABLE, SANDBOX_VARIABLE in os.environ)
    return _sandboxed if mark is _mark else mark


def _set_mark(sandboxed: bool) -> None:
    global _sandboxed
    _sandboxed = sandboxed
    _process_config()[SANDBOX_VARIABLE] = _mark
    if sandboxed:
        os.environ[SANDBOX_VARIABLE] = "1"
    else:
        os.environ.pop(SANDBOX_VARIABLE, None)


def _follow_active() -> None:
    """Bring the mark in line with the replays that are running. Call it with the lock held."""
    _set_mark(any(session.mode != "live" for session in _active) if _active else _marked_before)


_sandboxed = False
_set_mark(_marked())  # at once, so that a `Process` that is built before the first replay has it as well


@contextlib.contextmanager
def replaying(session: ReplaySession) -> Iterator[ReplaySession]:
    """The first execution opened inside this block is the run of `session`'s replay."""
    global _marked_before
    token = _pending.set(session)
    with _lock:
        if not _active:
            _marked_before = _marked()
        _active.append(session)
        _follow_active()
    try:
        yield session
    finally:
        with _lock:
            _active.remove(session)
            _follow_active()
        _pending.reset(token)


def in_sandbox() -> bool:
    session = _pending.get()
    return _marked() if session is None else session.mode != "live"


def take_pending() -> ReplaySession | None:
    """The replay session waiting for an execution, if any. Each session is handed out once."""
    session = _pending.get()
    if session is None or session.started:
        return None
    session.started = True
    return session
