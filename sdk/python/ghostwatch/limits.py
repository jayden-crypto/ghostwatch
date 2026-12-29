"""Limits on what a tool may be called with: `@gw.tool(limits=[gw.max_value("amount", 200)])`.

They live in the agent's code and hold without Ghostwatch and outside a run. They protect against an agent's
mistakes. They are no sandbox: only calls through the decorated function are covered.
"""

from __future__ import annotations

import inspect
import math
import numbers
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

OBSERVE, ENFORCE = "observe", "enforce"
OVER, UNREADABLE = "over", "unreadable"
SHOWN_CHARS = 100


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
    if mode not in (OBSERVE, ENFORCE):
        raise ValueError(f'mode must be "{OBSERVE}" or "{ENFORCE}", not {mode!r}')
    return MaxValue(field, limit, mode)


class ToolLimits:
    """The limits of one tool."""

    def __init__(self, tool: str, limits: Sequence[MaxValue], signature: inspect.Signature) -> None:
        if not isinstance(limits, (list, tuple)) or not all(isinstance(limit, MaxValue) for limit in limits):
            raise TypeError("limits must be a list of limits such as ghostwatch.max_value(...)")
        self._tool = tool
        self._limits = limits
        parameters = signature.parameters
        keywords = [name for name, p in parameters.items() if p.kind is p.VAR_KEYWORD]
        self._keywords = keywords[0] if keywords else None  # where arguments without a parameter end up
        for limit in limits:
            if limit.field not in parameters and self._keywords is None:
                raise ValueError(f"{tool} has a limit on {limit.field!r}, but no argument of that name")

    def passed(self, arguments: dict[str, Any] | None) -> Passed | None:
        """The limit that this call goes over, first one that stops it. `arguments` is None if they don't fit."""
        found = [
            passed for limit in self._limits if (passed := limit.check(self._value(limit.field, arguments)))
        ]
        return next((passed for passed in found if passed.stops), found[0] if found else None)

    def _value(self, field: str, arguments: dict[str, Any] | None) -> Any:
        if arguments is None:
            return None
        if field in arguments:
            return arguments[field]
        return arguments.get(self._keywords, {}).get(field)
