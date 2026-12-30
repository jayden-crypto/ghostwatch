"""Did a tool call do what it reported? A check that the agent's developer wrote looks it up, and this compares.

The SDK only sends what the check saw (`outcome.checked`). Whether that fits is decided here, once for every way in
which an agent can be connected.
"""

import math
from typing import Any

from app.models import Step
from app.services.evidence import json_excerpt

MATCH, MISMATCH, UNKNOWN = "match", "mismatch", "unknown"
TOO_LARGE = "too_large"  # a value was cut at ingestion, so nobody can compare it
# Adding up floats leaves an error in the 16th digit. A real difference is far above it, also in the smallest coins.
ROUNDING = 1e-9
SHOWN_CHARS = 60  # of a value inside a sentence


def same_value(a: Any, b: Any) -> bool:
    """Whether two JSON values are the same. 45 and 45.0 are, and so are 0.1 + 0.2 and 0.3."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same_value(a[key], b[key]) for key in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(same_value, a, b))
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, float) or isinstance(b, float):
        if not (isinstance(a, int | float) and isinstance(b, int | float)):
            return False
        try:
            return a == b or math.isclose(a, b, rel_tol=1e-12, abs_tol=ROUNDING)
        except OverflowError:  # a whole number beyond every float
            return False
    return a == b


def _is_nothing(value: Any) -> bool:
    """A sum of 0 or an empty list. A sum of floats that should be 0 often misses it by a little."""
    return not value or (isinstance(value, float) and abs(value) <= ROUNDING)


def _is_cut(value: Any) -> bool:
    return isinstance(value, dict) and value.get("_truncated") is True


def outcome_of(step_status: str, payload: dict[str, Any], checked_at: str) -> dict[str, Any]:
    """What is stored on the step, from the stored payload of its `outcome.checked` event."""
    answer, expected, observed = payload["answer"], payload["expected"], payload["observed"]
    reason = payload["reason"]
    if answer == "no_answer":
        result = UNKNOWN
    elif step_status == "failed":
        # The tool says that nothing happened. So whatever there is, and however much, contradicts it. A sum of 0
        # or an empty list is nothing too, unless that is what the call should have led to.
        found_nothing = answer == "nothing" or (_is_nothing(observed) and not _is_nothing(expected))
        result = MATCH if found_nothing else MISMATCH
    elif answer == "nothing":
        result = MISMATCH
    elif _is_cut(expected) or _is_cut(observed):
        result, reason = UNKNOWN, TOO_LARGE
    else:
        result = MATCH if same_value(expected, observed) else MISMATCH
    return {
        "check": payload["check"],
        "result": result,
        "expected": expected,
        "observed": observed,
        "reason": reason,
        "error": payload["error"],
        "checked_at": checked_at,
    }


def _shown(value: Any) -> str:
    text = json_excerpt(value)
    return text if len(text) <= SHOWN_CHARS else f"{text[:SHOWN_CHARS]}…"


def has_result(step: Step, result: str) -> bool:
    return step.outcome is not None and step.outcome["result"] == result


def expected_value(step: Step) -> Any:
    """None for a call that failed: then nothing should be there, whatever the check expected."""
    return step.outcome["expected"] if step.status == "completed" else None


def what_the_check_saw(step: Step) -> str:
    """For the middle of a sentence about a step with an outcome: what it reported and what its check says."""
    outcome = step.outcome
    text = f"reported {'success' if step.status == 'completed' else 'a failure'}, "
    check = f"the check {outcome['check']}"
    if outcome["result"] == UNKNOWN:
        error = outcome["error"] or {}
        why = {
            "error": f"it failed with {error.get('type')}: {error.get('message')}".removesuffix("."),
            "timeout": "it took too long",
            "not_run": "it did not run to its end",
            TOO_LARGE: "the values are too large to compare",
        }[outcome["reason"]]
        return f"{text}and {check} gave no answer: {why}"
    found = "found nothing" if outcome["observed"] is None else f"found: {_shown(outcome['observed'])}"
    expected = expected_value(step)
    wanted = "" if expected is None else f" (expected: {_shown(expected)})"
    return f"{text}{'but' if outcome['result'] == MISMATCH else 'and'} {check} {found}{wanted}"
