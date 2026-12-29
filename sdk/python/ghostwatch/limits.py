"""Limits on what a tool may be called with: `@gw.tool(limits=[gw.max_value("amount", 200)])`.

They live in the agent's code and hold without Ghostwatch and outside a run. They protect against an agent's
mistakes. They are no sandbox: only calls through the decorated function are covered.
"""

from __future__ import annotations

import inspect
import math
import numbers
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

OBSERVE, ENFORCE = "observe", "enforce"
OVER, UNREADABLE, NOT_ALLOWED = "over", "unreadable", "not_allowed"
SHOWN_CHARS = 100
SHOWN_TOOLS = 50  # of a list of allowed tools

_counting = threading.Lock()
program_agent: Any = None  # the agent of the last init(), for tools that are called outside a run


def unlock_counting_in_child() -> None:
    """In a forked process: a lock that another thread held then would stay locked for good."""
    global _counting
    _counting = threading.Lock()


def checked_mode(mode: str) -> str:
    if mode not in (OBSERVE, ENFORCE):
        raise ValueError(f'mode must be "{OBSERVE}" or "{ENFORCE}", not {mode!r}')
    return mode


class ToolLimitExceeded(Exception):
    """A tool was not run, because the call went over a limit that the tool declares with `mode="enforce"`.

    `limit` says which one and why, as it is recorded in the step's `metadata.limit`.
    """

    def __init__(
        self, message: str, *, tool_name: str | None = None, limit: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.tool_name = tool_name
        self.limit = limit


def _is_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (numbers.Real, Decimal)):
        return False
    try:
        return bool(value == value)  # NaN is not, in every number type
    except Exception:  # Decimal's signalling NaN, or a number type of the agent's own
        return False


def _shown(value: Any) -> Any:
    """A value as it goes into the step's metadata and into messages. Never raises."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value[:SHOWN_CHARS]
    try:
        if _is_number(value):
            if isinstance(value, numbers.Integral):
                return int(value) if abs(value) < 2**63 else str(value)[:SHOWN_CHARS]
            number = float(value)
            return number if math.isfinite(number) else str(value)
    except Exception:  # Python doesn't write out or convert a number of thousands of digits
        return f"<{type(value).__name__} too large to show>"
    return f"<{type(value).__name__}>"


@dataclass(frozen=True)
class Passed:
    """A limit that a call went over, or that could not be checked."""

    record: dict[str, Any]  # `metadata.limit`
    why: str  # the end of a sentence

    @property
    def stops(self) -> bool:
        return self.record["mode"] == ENFORCE

    def error(self, tool: str) -> ToolLimitExceeded:
        return ToolLimitExceeded(f"{tool} was not run: {self.why}", tool_name=tool, limit=self.record)


@dataclass(frozen=True)
class MaxValue:
    field: str
    limit: Any
    mode: str

    def check(self, value: Any) -> Passed | None:
        try:
            over = value > self.limit if _is_number(value) else None
        except Exception:  # a number type of the agent's own
            over = None
        if over is None:
            reason = UNREADABLE
            why = f"{self.field} has to be a number of at most {_shown(self.limit)}, and it is {_shown(value)!r}"
        elif over:
            reason, why = OVER, f"{self.field} is {_shown(value)}, and its limit is {_shown(self.limit)}"
        else:
            return None
        record = {
            "kind": "max_value",
            "field": self.field,
            "limit": _shown(self.limit),
            "value": _shown(value),
            "mode": self.mode,
            "reason": reason,
        }
        return Passed(record, why)


def max_value(field: str, limit: float | Decimal, *, mode: str = OBSERVE) -> MaxValue:
    """The highest value that the argument `field` may have. One that is missing or not a number counts as too high.

    With `mode="observe"` the call runs, and its step records that it was over the limit. With `mode="enforce"`
    it doesn't run and raises ToolLimitExceeded.
    """
    if not _is_number(limit) or abs(limit) == math.inf:
        raise ValueError(f"the limit of {field!r} must be a number, not {limit!r}")
    return MaxValue(field, limit, checked_mode(mode))


@dataclass(frozen=True)
class MaxCalls:
    limit: int
    mode: str

    def check(self, number: int, whole: str) -> Passed | None:
        if number <= self.limit:
            return None
        record = {
            "kind": "max_calls",
            "field": None,
            "limit": self.limit,
            "value": number,
            "mode": self.mode,
            "reason": OVER,
        }
        return Passed(record, f"it is call {number} of this {whole}, and the limit is {self.limit}")


def max_calls(limit: int, *, mode: str = OBSERVE) -> MaxCalls:
    """How often one run may call the tool. Failed calls and retries count too. Calls that were stopped don't.

    Outside a run it counts the calls since the program started. `mode` works as in max_value.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError(f"the highest number of calls must be a whole number from 1, not {limit!r}")
    return MaxCalls(limit, checked_mode(mode))


Limit = MaxValue | MaxCalls


def checked_tools(allowed: Any) -> None:
    if allowed is None:
        return
    if not isinstance(allowed, (list, tuple, set, frozenset)) or not all(isinstance(n, str) for n in allowed):
        raise TypeError("allowed_tools must be a list of tool names, or None for every tool")


def _allowed(agent: Any, tool: str) -> Passed | None:
    """None if this agent may call the tool."""
    names = getattr(agent, "allowed_tools", None)
    if names is None or tool in names:
        return None
    shown = sorted(names)[:SHOWN_TOOLS]
    if len(names) > len(shown):
        shown.append(f"… and {len(names) - len(shown)} more")
    record = {
        "kind": "allowed_tools",
        "field": None,
        "limit": shown,
        "value": tool,
        "mode": agent.allowed_tools_mode,
        "reason": NOT_ALLOWED,
    }
    return Passed(record, "it is not one of the agent's allowed tools")


class CallCounts:
    """How often each tool was called: in one run, or outside of any."""

    def __init__(self, whole: str) -> None:
        self.whole = whole  # what the calls are counted in, for a sentence
        self._calls: dict[str, int] = {}

    def count(self, tool: str, limits: Sequence[MaxCalls]) -> list[Passed]:
        """Counts this call, unless one of the limits stops it. Returns those that it goes over."""
        with _counting:
            number = self._calls.get(tool, 0) + 1
            passed = [over for limit in limits if (over := limit.check(number, self.whole))]
            if not any(over.stops for over in passed):
                self._calls[tool] = number
            return passed

    def give_back(self, tool: str) -> None:
        with _counting:
            self._calls[tool] -= 1


outside_a_run = CallCounts("program")


class ToolLimits:
    """The limits of one tool."""

    def __init__(self, tool: str, limits: Sequence[Limit], signature: inspect.Signature) -> None:
        if not isinstance(limits, (list, tuple)) or not all(isinstance(limit, Limit) for limit in limits):
            raise TypeError("limits must be a list of limits such as ghostwatch.max_value(...)")
        self._tool = tool
        self._values = [limit for limit in limits if isinstance(limit, MaxValue)]
        self.calls = [limit for limit in limits if isinstance(limit, MaxCalls)]
        parameters = signature.parameters
        keywords = [name for name, p in parameters.items() if p.kind is p.VAR_KEYWORD]
        self._keywords = keywords[0] if keywords else None  # where arguments without a parameter end up
        for limit in self._values:
            if limit.field not in parameters and self._keywords is None:
                raise ValueError(f"{tool} has a limit on {limit.field!r}, but no argument of that name")

    def passed(self, arguments: dict[str, Any] | None, agent: Any, counts: CallCounts) -> Passed | None:
        """The limit that this call goes over, first one that stops it. `arguments` is None if they don't fit.

        A call that isn't stopped is counted.
        """
        found = [_allowed(agent, self._tool)]
        found += [limit.check(self._value(limit.field, arguments)) for limit in self._values]
        over = [passed for passed in found if passed is not None]
        if self.calls and not any(passed.stops for passed in over):
            over += counts.count(self._tool, self.calls)
        return next((passed for passed in over if passed.stops), over[0] if over else None)

    def _value(self, field: str, arguments: dict[str, Any] | None) -> Any:
        if arguments is None:
            return None
        if field in arguments:
            return arguments[field]
        return arguments.get(self._keywords, {}).get(field)
