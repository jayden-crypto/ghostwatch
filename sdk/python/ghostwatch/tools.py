"""`@ghostwatch.tool` and `@ghostwatch.llm_call`: record every call of a function as a step."""

from __future__ import annotations

import contextlib
import functools
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterator, Sequence
from typing import Any, TypeVar, overload

from ghostwatch import limits as limits_module
from ghostwatch.control import SideEffectBlocked
from ghostwatch.execution import is_a, run_of_this_call, to_send
from ghostwatch.limits import CallCounts, Limit, ToolLimitExceeded, ToolLimits
from ghostwatch.replay import (
    BLOCKED,
    EXECUTED,
    RECORDED,
    SandboxRecordingMissing,
    in_sandbox,
    recorded_exception,
)

F = TypeVar("F", bound=Callable[..., Any])
logger = logging.getLogger("ghostwatch")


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
    limits: Sequence[Limit] = (),
) -> F:
    signature = inspect.signature(function)
    tool_limits = ToolLimits(name, limits, signature)
    outside_a_run = CallCounts("program")
    warned: set[str] = set()  # the kinds of limit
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
        if run is None and source == BLOCKED:
            raise SandboxRecordingMissing(blocked_because)
        try:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            arguments = dict(bound.arguments)
        except TypeError:
            arguments = None  # the call itself will raise below
        agent = limits_module.program_agent if run is None else getattr(run._sender, "agent", None)
        counts = outside_a_run if run is None else run._tool_calls
        over_limit = tool_limits.passed(arguments, agent if is_tool else None, counts)
        if run is None:
            if over_limit is not None and over_limit.stops:
                raise over_limit.error(name)
            if over_limit is not None and over_limit.record["kind"] not in warned:
                warned.add(over_limit.record["kind"])
                logger.warning("Ghostwatch: %s ran outside a run, although %s", name, over_limit.why)
            yield _Call()
            return
        call_input: Any = {"args": list(args), "kwargs": kwargs} if arguments is None else arguments
        metadata: dict[str, Any] = {"side_effects": info["side_effects"]} if is_tool else {}
        if info.get("may_repeat"):
            metadata["may_repeat"] = True
        if run.replay is not None:
            safe = not info["side_effects"]
            source, recording, blocked_because = run.replay.resolve(
                step_type, name, to_send(call_input), safe=safe, yields=yields
            )
            if over_limit is not None and over_limit.stops:
                source = BLOCKED  # its recording is used up all the same, so that the other calls keep theirs
        if over_limit is not None:
            metadata["limit"] = over_limit.record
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
        let_through = False
        try:
            with step:  # raises SideEffectBlocked itself when a paused run may not make this call
                let_through = True
                if over_limit is not None and over_limit.stops:
                    raise over_limit.error(name)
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
        except (SideEffectBlocked, ToolLimitExceeded):
            if tool_limits.calls and not let_through and not (over_limit is not None and over_limit.stops):
                counts.give_back(name)  # the pause refused it
            raise  # the tool never ran, so this is neither a failed attempt nor a success
        except BaseException:
            run._record_tool_result(name, failed=True)
            raise
        run._record_tool_result(name, failed=False)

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
    limits: Sequence[Limit] = (),
) -> Callable[[F], F]: ...


def tool(
    func: Any = None,
    *,
    side_effects: bool = True,
    name: str | None = None,
    may_repeat: bool = False,
    limits: Sequence[Limit] = (),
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
    `limits=[ghostwatch.max_value("amount", 200)]` flags every call over a limit. With `mode="enforce"` such a
    call doesn't run: it raises ToolLimitExceeded. `max_calls` limits the calls in a run. Limits also hold outside an execution and in a replay.
    Apart from that, outside an execution the function runs exactly as if it were not decorated.
    """

    def decorate(function: F) -> F:
        tool_name = name or function.__name__
        info: dict[str, Any] = {"name": tool_name, "side_effects": side_effects}
        if may_repeat:
            info["may_repeat"] = True
        return _recorded(
            function, step_type="tool_call", name=tool_name, model=None, info=info, limits=limits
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
