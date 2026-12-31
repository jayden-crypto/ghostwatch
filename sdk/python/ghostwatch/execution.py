"""Executions and steps: context managers that turn a run into the Ghostwatch event stream."""

from __future__ import annotations

import asyncio
import contextvars
import json
import operator
import threading
import traceback
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from types import TracebackType
from typing import Any

from ghostwatch.control import ControlSession
from ghostwatch.replay import EXECUTED, ReplaySession, take_pending, unlock_sandbox_in_child

_current_execution: contextvars.ContextVar[Execution | None] = contextvars.ContextVar(
    "ghostwatch_execution", default=None
)
_current_step: contextvars.ContextVar[Step | None] = contextvars.ContextVar("ghostwatch_step", default=None)
_open_runs: list[Execution] = []  # those inside their `with` block, of every thread
_open_runs_lock = threading.Lock()


def after_fork_in_child() -> None:
    """Only the forking thread lives on here, and a lock that another one held is locked for good."""
    global _open_runs_lock
    _open_runs_lock = threading.Lock()
    unlock_sandbox_in_child()
    for run in _open_runs:
        run.continue_in_child()


LOG_LEVELS = ("debug", "info", "warning", "error")
OTHER_LOG_LEVELS = {"warn": "warning", "critical": "error", "fatal": "error"}  # as other libraries call them
STEP_TYPES = ("input", "llm_call", "tool_call", "retrieval", "reasoning", "output", "custom")


def current_execution() -> Execution | None:
    return _current_execution.get()


def run_of_this_call() -> Execution | None:
    """The run a decorated call belongs to.

    A new thread doesn't know the run it works for, unless it was given the context. If just one run is open,
    the call is taken to be that run's: otherwise it would not be recorded, and neither a pause nor a sandbox
    replay would cover it. In the thread that opened the run, a call without a run really is outside it.
    """
    run = _current_execution.get()
    if run is not None:
        return run
    with _open_runs_lock:
        runs = list(_open_runs)
    # In a forked process, the parent's run is open as well. One that was opened here comes first.
    runs = [run for run in runs if not run._in_child] or runs
    if any(run.thread_id == threading.get_ident() for run in runs):
        return None
    if len(runs) > 1:
        runs[0]._sdk.warn_once(
            "a tool was called in a thread while several runs are open, so it is not known whose it is: it is "
            "neither recorded nor held by a pause. Start the thread with contextvars.copy_context().run"
        )
    return runs[0] if len(runs) == 1 else None


def format_timestamp(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return f"{value:%Y-%m-%dT%H:%M:%S}.{value.microsecond // 1000:03d}Z"


MAX_VALUE_BYTES = 64 * 1024  # Ghostwatch keeps no more of an input or output than a preview above this size
PREVIEW_CHARS = 2000
MAX_NESTING = 100  # for values that need more than a plain copy


def to_json(value: Any) -> Any:
    """A JSON-safe copy of `value`, without secrets. Never raises: anything unserialisable becomes its repr."""
    return _without_secrets(_Copier().copy(value))


HIDDEN = "[hidden]"
HIDDEN_NAMES = (
    "password", "passwd", "secret", "client_secret", "api_key", "access_token", "refresh_token", "private_key",
    "authorization", "cookie", "set_cookie", "card_number", "cvv", "cvc", "ssn",
)  # fmt: skip


def _plain(name: str) -> str:
    """apiKey, API_KEY and api-key are the same name."""
    return name.lower().replace("_", "").replace("-", "")


_hidden_names = frozenset(map(_plain, HIDDEN_NAMES))


def hide(names: Iterable[str]) -> None:
    global _hidden_names
    _hidden_names = frozenset(map(_plain, names))


def _without_secrets(copy: Any) -> Any:
    """Changes the copy itself. Only looks at names: a key in the middle of a text stays."""
    waiting = [copy]
    seen: set[int] = set()
    while waiting:
        value = waiting.pop()
        if not isinstance(value, (dict, list)) or id(value) in seen:
            continue
        seen.add(id(value))
        if isinstance(value, dict):
            for name, item in value.items():
                if item is not None and not isinstance(item, bool) and _plain(name) in _hidden_names:
                    value[name] = HIDDEN
        waiting.extend(value.values() if isinstance(value, dict) else value)
    return copy


def to_send(value: Any) -> Any:
    """`to_json` for an input or output. A large one is cut as Ghostwatch does it (`truncate_json` there).

    Otherwise large values would fill the agent's memory while Ghostwatch is unreachable.
    """
    copy = to_json(value)
    if copy is None or isinstance(copy, (bool, int, float)):
        return copy
    encoded = json.dumps(copy, separators=(",", ":"), ensure_ascii=False)
    size = len(encoded.encode("utf-8", "surrogatepass"))
    if size <= MAX_VALUE_BYTES:
        return copy
    preview = copy if isinstance(copy, str) else encoded
    return {"_truncated": True, "original_bytes": size, "preview": preview[:PREVIEW_CHARS]}


class _Copier:
    """Copies one value. Goes into each container once, so that a value that contains itself has an end."""

    def __init__(self) -> None:
        self._copies: dict[int, Any] = {}  # by id; None while the container is being copied
        self._kept: list[Any] = []  # those containers, because the id of one that is gone may be used again
        self._contains_itself = False

    def copy(self, value: Any, level: int = 0) -> Any:
        try:
            # Events are sent later. Without a copy they would show what the agent has made of `value` by then.
            return json.loads(json.dumps(value, allow_nan=False))  # NaN and infinity are not JSON
        except Exception:  # not JSON, contains itself, nested too deeply, or changed by another thread
            pass
        if not is_a(value, (dict, list, tuple, set, frozenset)):
            return _shown(value, repr)
        kind = type(value).__name__
        if level >= MAX_NESTING:
            return f"<{kind} nested too deeply>"
        if id(value) in self._copies:
            copy = self._copies[id(value)]
            if copy is None:
                self._contains_itself = True
                return f"<{kind} that contains this>"
            # With copies of copies, a value that contains itself could get as large as you like.
            return f"<{kind} shown before>" if self._contains_itself else copy
        self._copies[id(value)] = None
        self._kept.append(value)
        try:
            if isinstance(value, dict):
                copy = {_shown(key, str): self.copy(item, level + 1) for key, item in value.items()}
            else:
                copy = [self.copy(item, level + 1) for item in value]
        except Exception:  # changed by another thread meanwhile
            copy = f"<{kind} that cannot be shown>"
        self._copies[id(value)] = copy
        return copy


def is_a(value: Any, kind: type | tuple[type, ...]) -> bool:
    """`isinstance`, also for an object that loads what it stands for when it is looked at, and fails."""
    try:
        return isinstance(value, kind)
    except Exception:
        return False


def _shown(value: Any, how: Callable[[Any], str]) -> str:
    """`str` or `repr` of anything, also of an object whose own method for that is broken."""
    try:
        return how(value)
    except Exception:
        return f"<{type(value).__name__} that cannot be shown>"


def _text(value: Any) -> str:
    """What an API field for text takes. The agent may have passed an enum or a model object."""
    return value if is_a(value, str) else _shown(value, str)


def _named(value: Any) -> dict[str, Any]:
    """What an API field for named values takes. Something else than a dict is kept as one of them."""
    if value is None:
        return {}
    return value if is_a(value, dict) else {"value": value}


def _tags(value: Any) -> list[str]:
    """One tag instead of a list of them is a likely mistake, and no reason to lose the run."""
    if is_a(value, Iterable) and not is_a(value, str):
        return [_text(tag) for tag in value]
    return [] if value is None or (is_a(value, str) and not value) else [_text(value)]


def _whole_number(value: Any, *, least: int) -> int | None:
    """What an API field for a count takes, or None if `value` isn't one."""
    try:
        number = int(value) if isinstance(value, float) and value.is_integer() else operator.index(value)
    except Exception:
        return None
    return number if least <= number < 2**31 else None


def error_info(exc: BaseException) -> dict[str, Any]:
    return {
        "type": type(exc).__name__,
        "message": _shown(exc, str),
        "stacktrace": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
    }


class _Gate:
    """What a checkpoint said: nothing may stop the step, or why its side effects are blocked."""

    def __init__(self, control: ControlSession, reason: str | None) -> None:
        self._control, self._reason = control, reason

    def error_for(self, step: Step) -> Exception | None:
        if self._reason is None or not step._has_side_effects():
            return None
        return self._control.blocked(step.tool_name or step.name, self._reason)


class Step:
    """One recorded step. Set `output`, `tokens_input`, `tokens_output` or `metadata` inside the block."""

    def __init__(
        self,
        execution: Execution,
        name: str,
        type: str,
        *,
        input: Any = None,
        tool_name: str | None = None,
        model: str | None = None,
        attempt: int = 1,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if type not in STEP_TYPES:
            raise ValueError(f"step type must be one of {STEP_TYPES}, not {type!r}")
        self.id = f"stp_{uuid.uuid4().hex}"
        self.name = _text(name) or type
        self.type = type
        self.input = input
        self.tool_name = tool_name
        self.model = model
        self.attempt = _whole_number(attempt, least=1) or 1
        if self.attempt != attempt:
            execution._sdk.warn_once("a step's attempt starts at 1; another value is recorded as 1")
        self.output: Any = None
        self.tokens_input: int | None = None
        self.tokens_output: int | None = None
        self.metadata: dict[str, Any] = {}
        self._start_metadata = _named(metadata)
        self._execution = execution
        self._token: contextvars.Token[Step | None] | None = None
        self._gate: _Gate | None = None  # set if it has waited at its checkpoint already

    async def __aenter__(self) -> Step:
        """`async with run.step(...)`: while a pause holds the step, the rest of the event loop goes on."""
        self._gate = await self._execution._gate(self.type, self.name)
        return self.__enter__()

    async def __aexit__(self, *exc_info: Any) -> Any:
        return self.__exit__(*exc_info)

    def __enter__(self) -> Step:
        # Before anything is recorded, so time spent on hold is not part of the step.
        blocked = self._execution._checkpoint(self) if self._gate is None else self._gate.error_for(self)
        parent = _current_step.get()
        self._token = _current_step.set(self)
        self._execution._emit(
            "step.started",
            {
                "step_id": self.id,
                "parent_step_id": parent.id if parent is not None else None,
                "name": self.name,
                "step_type": self.type,
                "input": to_send(self.input),
                "tool_name": None if self.tool_name is None else _text(self.tool_name),
                "model": None if self.model is None else _text(self.model),
                "attempt": self.attempt,
                "metadata": _named(to_json(self._metadata_at_start())),
            },
        )
        if blocked is not None:
            # Raised as this step's own failure: the body of the `with` block never runs.
            try:
                raise blocked
            except Exception as exc:
                self.__exit__(type(exc), exc, exc.__traceback__)
                raise
        return self

    def _has_side_effects(self) -> bool:
        """A tool call that does not declare `side_effects=False` counts as having them."""
        return self.type == "tool_call" and self._start_metadata.get("side_effects") is not False

    def _tokens(self, value: Any) -> int | None:
        tokens = _whole_number(value, least=0)
        if tokens is None and value is not None:
            self._execution._sdk.warn_once(
                "tokens must be whole numbers; another value is recorded as unknown"
            )
        return tokens

    def _metadata_at_start(self) -> dict[str, Any]:
        metadata = dict(self._start_metadata)
        if self._execution.replay is not None:
            # The agent's own steps always run. Decorated calls set this themselves.
            metadata.setdefault("replay_source", EXECUTED)
        return metadata

    def _metadata_at_end(self) -> dict[str, Any]:
        return _named(to_json(self.metadata))

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> bool:
        if self._token is not None:
            _current_step.reset(self._token)
        if exc is None:
            self._execution._emit(
                "step.completed",
                {
                    "step_id": self.id,
                    "output": to_send(self.output),
                    "tokens_input": self._tokens(self.tokens_input),
                    "tokens_output": self._tokens(self.tokens_output),
                    "metadata": self._metadata_at_end(),
                },
            )
        else:
            self._execution._emit(
                "step.failed", {"step_id": self.id, "error": error_info(exc), "output": to_send(self.output)}
            )
        return False  # never swallow the agent's exception


class Execution:
    """One run of the agent. Use `with ghostwatch.execution(...) as run:`."""

    def __init__(
        self,
        sdk: Any,
        *,
        input: Any = None,
        config: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        replay_of: str | None = None,
        replay_id: str | None = None,
        controllable: bool = False,
        max_pause_s: float = 600.0,
        unreachable_s: float = 30.0,
        require_contact: bool = False,
    ) -> None:
        if not (max_pause_s > 0 and unreachable_s > 0):
            raise ValueError("max_pause_s and unreachable_s must be positive")
        self.id: str | None = None  # assigned in the background once Ghostwatch has created it
        self.start_key = uuid.uuid4().hex  # the same for every try to create it, so that it is created once
        self.input = input
        self.config = {} if config is None else config
        self.tags = [] if tags is None else tags
        self.replay_of = replay_of
        self.replay_id = replay_id
        self.replay: ReplaySession | None = None  # set when this execution is the run of a replay
        self.controllable = controllable
        self._limits = {
            "max_pause_s": max_pause_s,
            "unreachable_s": unreachable_s,
            "require_contact": require_contact,
        }
        self._control: ControlSession | None = None
        self.output: Any = None
        self._sdk = sdk
        self._seq = 0
        self._lock = threading.Lock()
        self._consecutive_failures: dict[str, int] = {}
        self._started_at: datetime | None = None
        self.thread_id: int | None = None  # the thread that opened it
        self._sender = sdk.transport
        self._in_child = False  # this is a copy in a forked process: the parent goes on recording the run
        self._token: contextvars.Token[Execution | None] | None = None

    def step(
        self,
        name: str,
        type: str = "custom",
        *,
        input: Any = None,
        tool_name: str | None = None,
        model: str | None = None,
        attempt: int = 1,
        metadata: dict[str, Any] | None = None,
    ) -> Step:
        return Step(
            self,
            name,
            type,
            input=input,
            tool_name=tool_name,
            model=model,
            attempt=attempt,
            metadata=metadata,
        )

    def log(self, message: str, level: str = "info") -> None:
        step = _current_step.get()
        name = _text(level).lower()
        name = OTHER_LOG_LEVELS.get(name, name)
        if name not in LOG_LEVELS:
            self._sdk.warn_once(
                f"a log level is one of {', '.join(LOG_LEVELS)}; another one is recorded as info"
            )
            name = "info"
        self._emit("log", {"level": name, "message": _text(message), "step_id": step.id if step else None})

    def instructions(self) -> list[str]:
        """Instructions people have sent to this run since the last call, oldest first.

        Ghostwatch records that the agent has read them. Acting on them is up to the agent. Always
        empty for a run that is not controllable.
        """
        return self._control.take_instructions() if self._control is not None else []

    def create_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "input": to_send(self.input),
            "config": _named(to_json(self.config)),
            "tags": _tags(self.tags),
            "started_at": format_timestamp(self._started_at or self._sdk.now()),
        }
        if self.replay_of is not None:
            payload["replay_of"] = self.replay_of
        if self.replay_id is not None:
            payload["replay_id"] = self.replay_id
        if self.controllable:
            payload["controllable"] = True
        return payload

    def __enter__(self) -> Execution:
        self._started_at = self._sdk.now()
        self._token = _current_execution.set(self)
        self.thread_id = threading.get_ident()
        with _open_runs_lock:
            _open_runs.append(self)
        self._sdk.last_execution = self
        session = take_pending()
        if session is not None:
            self.replay = session
            self.replay_of = session.original["id"]
            self.replay_id = session.replay_id
        # A replay re-runs a recording, so nobody steers it. Without init() there is nothing to poll.
        self.controllable = self.controllable and self.replay_of is None and self._sdk.initialised
        self._open()
        if self.controllable:
            self._start_control()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> bool:
        with _open_runs_lock:
            if self in _open_runs:
                _open_runs.remove(self)
        if self._token is not None:
            _current_execution.reset(self._token)
        if self._control is not None:
            self._control.close()
        if exc is None:
            self._emit("execution.completed", {"output": to_send(self.output)}, terminal=True)
        else:
            self._emit("execution.failed", {"error": error_info(exc)}, terminal=True)
        return False

    # -- internals -----------------------------------------------------------------------------

    def _open(self) -> None:
        """Show the run in Ghostwatch at once. Otherwise one that hangs before its first step never appears."""
        try:
            self._sender = self._sdk.transport  # for the whole run: two of them could send its end first
            self._sender.open(self)
        except Exception:
            self._sdk.warn_once("could not open the run early; it appears with its first event")

    def _start_control(self) -> None:
        try:
            control = ControlSession(self, **self._limits)
            control.start()
            self._control = control
        except Exception:
            self._sdk.warn_once("could not start run control; the agent continues and cannot be paused")

    def _checkpoint(self, step: Step) -> Exception | None:
        """Wait here while the run is paused. Returns the error to raise if `step` may not run."""
        if self._control is None:
            return None
        return _Gate(self._control, self._control.checkpoint(step.type, step.name)).error_for(step)

    async def _gate(self, step_type: str, name: str) -> _Gate | None:
        """Wait while the run is paused, without holding up the event loop. None: the step has to wait by itself."""
        if self._control is None:
            return None
        try:
            asyncio.get_running_loop()
        except RuntimeError:  # another async library
            return None
        return _Gate(self._control, await self._control.checkpoint_async(step_type, name))

    def continue_in_child(self) -> None:
        """Pauses and a sandbox replay go on covering this process, but both would number their events alike."""
        self._in_child = True
        self._lock = threading.Lock()
        if self.replay is not None:
            self.replay.unlock_in_child()
        if self._control is not None:
            self._control.restart_in_child()

    def _emit(self, type: str, payload: dict[str, Any], *, terminal: bool = False) -> None:
        """Queue one event. Recording must never break the agent, so every failure is swallowed."""
        if self._in_child:
            self._sdk.warn_once(
                "a forked process can't record in its parent's run; what it does there is missing from the "
                "trace. Open an execution of its own in it"
            )
            return
        try:
            with self._lock:
                self._seq += 1
                event = {
                    "seq": self._seq,
                    "type": type,
                    "timestamp": format_timestamp(self._sdk.now()),
                    "payload": payload,
                }
                self._sender.enqueue(self, event, terminal=terminal)
        except Exception:
            self._sdk.warn_once("could not record an event; the agent continues")

    def _next_attempt(self, tool_name: str) -> int:
        """1 for a first call; n + 1 after n consecutive failed calls of the same tool in this run."""
        with self._lock:
            return self._consecutive_failures.get(tool_name, 0) + 1

    def _record_tool_result(self, tool_name: str, *, failed: bool) -> None:
        with self._lock:
            self._consecutive_failures[tool_name] = (
                self._consecutive_failures.get(tool_name, 0) + 1 if failed else 0
            )
