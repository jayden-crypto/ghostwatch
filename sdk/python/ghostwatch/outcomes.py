"""Checks that look up what a tool call really did: `@gw.tool(verify=...)`.

They run when the agent has finished, before the end of the run is reported. Ghostwatch gets what a check saw and
compares it with what the tool had reported. What a check does or fails to do never reaches the agent.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from ghostwatch.execution import error_info, in_check, is_a, to_json, to_send

if TYPE_CHECKING:
    from ghostwatch.execution import Execution

LIMIT_S = 10.0  # for all checks of a run together. The agent waits for them
_Finished = threading.Event


@dataclass(frozen=True)
class CheckedCall:
    """The call that a check looks into."""

    input: dict[str, Any]  # the arguments by name, as they were when the call began
    output: Any  # what the tool returned; None if it failed


@dataclass(frozen=True)
class Seen:
    observed: Any
    expected: Any


def seen(observed: Any, *, expected: Any) -> Seen:
    """What a check returns: what is there now (None for nothing), and what a successful call leads to."""
    if expected is None:
        raise ValueError("`expected` is what a successful call leads to, so it can't be None")
    return Seen(observed, expected)


Verify = Callable[[CheckedCall], Any]


def copied(value: Any) -> Any:
    """The containers copied, so that a tool can't change what its check gets. Everything else is the same object."""
    try:
        return _copy(value)
    except Exception:  # it contains itself, or another thread changes it
        return value


def _copy(value: Any) -> Any:
    if type(value) is dict:
        return {key: _copy(item) for key, item in value.items()}
    if type(value) in (list, tuple, set):
        return type(value)(_copy(item) for item in value)
    return value


def _comparable(value: Any) -> Any:
    """A Decimal as a number, and a set in an order that doesn't change."""
    if is_a(value, Decimal):
        whole = value.is_finite() and value == value.to_integral_value()
        return int(value) if whole else float(value)
    if type(value) is dict:
        return {key: _comparable(item) for key, item in value.items()}
    if type(value) in (list, tuple):
        return [_comparable(item) for item in value]
    if type(value) in (set, frozenset):
        return sorted((_comparable(item) for item in value), key=repr)
    return value


async def _awaited(value: Awaitable[Any]) -> Any:
    return await value


@dataclass(frozen=True)
class _Noted:
    step_id: str
    verify: Verify
    call: CheckedCall
    failed: bool

    def answer(self) -> dict[str, Any]:
        try:
            result = self.verify(self.call)
            if is_a(result, Awaitable):
                result = asyncio.run(_awaited(result))
            if not is_a(result, Seen):
                # Most likely a forgotten `return`. Taking it for "nothing there" would be a false alarm.
                raise TypeError(f"the check returned {type(result).__name__} instead of ghostwatch.seen(...)")
            observed, expected = (to_send(_comparable(value)) for value in (result.observed, result.expected))
        except BaseException as exc:  # also a SystemExit: this is a thread of its own
            return {"answer": "no_answer", "reason": "error", "error": error_info(exc)}
        if observed is None:
            return {"answer": "nothing", "expected": expected}
        return {"answer": "seen", "expected": expected, "observed": observed}


def note_for_check(
    run: Execution, tool: str, step_id: str, verify: Verify, call: CheckedCall, *, failed: bool
) -> None:
    try:
        with run._lock:
            run._checks = run._checks or OutcomeChecks(run)
        run._checks.note(tool, step_id, verify, call, failed=failed)
    except Exception:
        run._sdk.warn_once(f"a call of {tool} can't be checked at the end of the run")


class OutcomeChecks:
    """The calls of one run that are to be checked at its end."""

    def __init__(self, run: Execution) -> None:
        self._run = run
        self._lock = threading.Lock()
        self._calls: dict[bytes, _Noted] = {}  # by tool and input

    def note(self, tool: str, step_id: str, verify: Verify, call: CheckedCall, *, failed: bool) -> None:
        """A check sees what all calls with the same input did together. So only one of them is checked: the last
        that succeeded, or the last if none did. A second try that is refused says nothing about the first."""
        text = json.dumps([tool, to_json(call.input)], sort_keys=True)
        key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()
        with self._lock:
            earlier = self._calls.get(key)
            if failed and earlier is not None and not earlier.failed:
                return
            self._calls.pop(key, None)  # so that the order is that of the calls that are checked
            self._calls[key] = _Noted(step_id, verify, call, failed)

    def run(self) -> None:
        """Runs one after the other, in a thread, because a check that hangs can't be stopped."""
        left = list(self._calls.values())
        finished, lock = _Finished(), threading.Lock()
        current: _Noted | None = None
        over = False

        def work() -> None:
            nonlocal current
            in_check.set(True)
            for noted in list(left):
                with lock:
                    if over:
                        return
                    current = noted
                answer = noted.answer()
                with lock:
                    if over:
                        return
                    left.remove(noted)
                    self._report(noted, answer)  # at once, because the run may have a short timeout
            finished.set()

        waited = False
        try:
            threading.Thread(target=work, name="ghostwatch-checks", daemon=True).start()
            finished.wait(LIMIT_S)
            waited = True
        finally:  # also after a Ctrl-C
            with lock:
                over = True
                for noted in left:
                    reason = "timeout" if waited and noted is current else "not_run"
                    self._report(noted, {"answer": "no_answer", "reason": reason})

    def _report(self, noted: _Noted, answer: dict[str, Any]) -> None:
        check = getattr(noted.verify, "__name__", None) or type(noted.verify).__name__
        self._run._emit("outcome.checked", {"step_id": noted.step_id, "check": check, **answer})
