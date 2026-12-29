"""Calls that went over a limit which the agent's code declares (`@gw.tool(limits=[...])`, `Agent(allowed_tools=[...])`).

The SDK checks the limit before the call and writes what it found into the step's `metadata.limit`. With the mode
`enforce` the call didn't run, with `observe` it did.
"""

import json
from collections.abc import Sequence
from typing import Any

from app.models import Step

REASONS = {
    "max_value": ("over", "unreadable"),
    "max_calls": ("over",),
    "allowed_tools": ("not_allowed",),
}

SHOWN_CHARS = 40  # of a value inside a sentence


def limit_passed(step: Step) -> dict[str, Any] | None:
    """`metadata.limit`, or None. An agent can write anything there, so something of another shape is no limit."""
    limit = (step.metadata_ or {}).get("limit")
    if (
        isinstance(limit, dict)
        and isinstance(kind := limit.get("kind"), str)
        and limit.get("reason") in REASONS.get(kind, ())
        and limit.get("mode") in ("observe", "enforce")
        and (kind != "max_value" or isinstance(limit.get("field"), str))
    ):
        return limit
    return None


def steps_over_a_limit(steps: Sequence[Step]) -> list[Step]:
    return [step for step in steps if limit_passed(step) is not None]


def was_stopped(step: Step) -> bool:
    return limit_passed(step)["mode"] == "enforce"


def _shown(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= SHOWN_CHARS else f"{text[:SHOWN_CHARS]}…"


def why(step: Step) -> str:
    limit = limit_passed(step)
    if limit["kind"] == "allowed_tools":
        return "it is not one of the agent's allowed tools"
    if limit["kind"] == "max_calls":
        return f"it is call {_shown(limit.get('value'))} of this run, and the limit is {_shown(limit.get('limit'))}"
    field, value, most = limit["field"][:SHOWN_CHARS], _shown(limit.get("value")), _shown(limit.get("limit"))
    if limit["reason"] == "over":
        return f"{field} is {value}, and its limit is {most}"
    return f"{field} has to be a number of at most {most}, and it is {value}"


def what_happened(step: Step) -> str:
    """The end of a sentence that begins with the step."""
    if was_stopped(step):
        return f"was not run: {why(step)}"
    if limit_passed(step)["kind"] == "allowed_tools":
        return f"was called, although {why(step)}"
    return f"went over a limit that only observes: {why(step)}"
