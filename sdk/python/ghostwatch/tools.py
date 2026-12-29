"""`@ghostwatch.tool` and `@ghostwatch.llm_call`: record every call of a function as a step."""

from __future__ import annotations

import contextlib
import functools
import inspect
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, TypeVar, overload

from ghostwatch.control import SideEffectBlocked
from ghostwatch.execution import is_a, run_of_this_call, to_send
from ghostwatch.outcomes import CheckedCall, Verify, copied, note_for_check
from ghostwatch.replay import (
    BLOCKED,
    EXECUTED,
    RECORDED,
    SandboxRecordingMissing,
    in_sandbox,
    recorded_exception,
)

F = TypeVar("F", bound=Callable[..., Any])


class _Call:
    """One call of a decorated function. `result` is already there if it comes from a replay's recording."""

    def __init__(self, source: str = EXECUTED) -> None:
        self.source = source
        self.result: Any = None


def _recorded(
    function: F,
    *,
    step_type: str,
    name: str,
    model: str | None,
    info: dict[str, Any],
    verify: Verify | None = None,
) -> F:
    signature = inspect.signature(function)
    is_tool = step_type == "tool_call"
    yields = inspect.isgeneratorfunction(function) or inspect.isasyncgenfunction(function)

    @contextlib.contextmanager
    def recording_of(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Iterator[_Call]:
        """Records the call that the `with` block makes, or raises instead if it must not be made."""
        run = run_of_this_call()
        source, recording, blocked_because = EXECUTED, None, None
        if (run is None or run.replay is None) and info["side_effects"] and in_sandbox():
            source, blocked_because = (
                BLOCKED,
                f"{name} was called outside the replayed run and is not declared side_effects=False, "
                "so it is not run in a sandbox replay",
            )
        if run is None:
            if source == BLOCKED:
                raise SandboxRecordingMissing(blocked_because)
            yield _Call()
            return
        try:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            call_input: Any = dict(bound.arguments)
        except TypeError:
            call_input = {"args": list(args), "kwargs": kwargs}  # the call itself will raise below
        metadata: dict[str, Any] = {"side_effects": info["side_effects"]} if is_tool else {}
        if info.get("may_repeat"):
            metadata["may_repeat"] = True
        if run.replay is not None:
            safe = not info["side_effects"]
            source, recording, blocked_because = run.replay.resolve(
                step_type, name, to_send(call_input), safe=safe, yields=yields
            )
        if run.replay is not None or source == BLOCKED:
            metadata["replay_source"] = source
        step = run.step(
            name,
            step_type,
            input=call_input,
            tool_name=name if is_tool else None,
            model=model,
            attempt=run._next_attempt(name),
            metadata=metadata,
        )
        call = _Call(source)
        checked_input = copied(call_input) if verify is not None else None  # before the tool can change it

        def note(*, failed: bool) -> None:
            # A sandbox replay leaves the outside world alone, and a check is code that may not.
            if verify is not None and source == EXECUTED and not in_sandbox():
                noted = CheckedCall(checked_input, None if failed else copied(call.result))
                note_for_check(run, name, step.id, verify, noted, failed=failed)

        try:
            with step:  # raises SideEffectBlocked itself when a paused run may not make this call
                if source == BLOCKED:
                    raise SandboxRecordingMissing(blocked_because)
                if source == RECORDED:
                    if recording["error"] is not None:
                        raise recorded_exception(recording["error"], function)
                    call.result = recording["output"]
                yield call
                if source == EXECUTED and is_a(call.result, Awaitable):
                    run._sdk.warn_once(
                        f"{name} returned something to be awaited, so what comes of it is not recorded. Put the "
                        "Ghostwatch decorator directly on the `async def`, below any other decorator"
                    )
                step.output = call.result
                usage = call.result.get("usage") if is_a(call.result, dict) else None
                if not is_tool and is_a(usage, dict) and source == EXECUTED:
                    # A served recording used no tokens in this run, so none are reported for it.
                    step.tokens_input = usage.get("input_tokens")
                    step.tokens_output = usage.get("output_tokens")
        except SideEffectBlocked:
            raise  # the tool never ran, so this is neither a failed attempt nor a success
        except BaseException:
            run._record_tool_result(name, failed=True)
            note(failed=True)
            raise
        run._record_tool_result(name, failed=False)
        note(failed=False)

    if inspect.iscoroutinefunction(function):

        @functools.wraps(function)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            with recording_of(args, kwargs) as call:
                if call.source != RECORDED:
                    call.result = await function(*args, **kwargs)
            return call.result
    else:

        @functools.wraps(function)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with recording_of(args, kwargs) as call:
                if call.source != RECORDED:
                    call.result = function(*args, **kwargs)
            return call.result

    wrapper.__ghostwatch_tool__ = info  # type: ignore[attr-defined]
    return wrapper  # type: ignore[return-value]


@overload
def tool(func: F) -> F: ...
@overload
def tool(
    *,
    side_effects: bool = True,
    name: str | None = None,
    may_repeat: bool = False,
    verify: Verify | None = None,
) -> Callable[[F], F]: ...


def tool(
    func: Any = None,
    *,
    side_effects: bool = True,
    name: str | None = None,
    may_repeat: bool = False,
    verify: Verify | None = None,
) -> Any:
    """Record calls of the decorated function as tool_call steps of the current execution.

    `side_effects` says whether the tool changes the outside world (sends, writes, pays). It defaults
    to True: a tool that does not say otherwise is treated as unsafe. Declare `side_effects=False` for
    read-only tools. The flag is stored with every call and decides what a sandbox replay may do: a
    recorded call is always served from the recording, and a call with no recording runs only if the
    tool is declared `side_effects=False`. In a controllable run it also decides what happens when a
    pause cannot be resolved: a tool with side effects then fails with SideEffectBlocked.
    `may_repeat=True` is for a tool that is meant to be called again and again with the same arguments,
    such as one that asks whether a job is done. Ghostwatch then does not take it for a loop.
    `verify` is a function that looks up what the call really did. It gets the call (`input`, `output`) and
    returns `ghostwatch.seen(what is there now, or None, expected=what a successful call leads to)`. It has to
    look up everything that was booked under the call's own key, so that a double booking shows. The checks run
    when the agent has finished, for at most 10 seconds together. Ghostwatch raises a critical anomaly if one
    saw something else than the tool had reported.
    Outside an execution the function runs exactly as if it were not decorated.
    """

    if verify is not None and not callable(verify):
        raise TypeError("verify must be a function that gets the call and returns ghostwatch.seen(...)")

    def decorate(function: F) -> F:
        tool_name = name or function.__name__
        info: dict[str, Any] = {"name": tool_name, "side_effects": side_effects}
        if may_repeat:
            info["may_repeat"] = True
        return _recorded(
            function, step_type="tool_call", name=tool_name, model=None, info=info, verify=verify
        )

    return decorate(func) if func is not None else decorate


@overload
def llm_call(func: F) -> F: ...
@overload
def llm_call(*, model: str | None = None, name: str | None = None) -> Callable[[F], F]: ...


def llm_call(func: Any = None, *, model: str | None = None, name: str | None = None) -> Any:
    """Record calls of the decorated function as llm_call steps of the current execution.

    If the function returns a dict with a `usage` dict holding `input_tokens` / `output_tokens`
    (the shape model APIs return), those are recorded as the step's token usage.
    """

    def decorate(function: F) -> F:
        step_name = name or function.__name__
        info = {"name": step_name, "side_effects": False}  # a model call reads, it does not act
        return _recorded(function, step_type="llm_call", name=step_name, model=model, info=info)

    return decorate(func) if func is not None else decorate
