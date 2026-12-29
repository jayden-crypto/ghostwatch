"""Calls that a pause or a limit refused.

The step fails with SideEffectBlocked or ToolLimitExceeded, but its tool never ran. That is the pause or the limit doing
its job, and it says nothing about the tool. So the rules about failures, retries and repeats leave these steps out.
The SDK doesn't count them as failed attempts either, but older versions of it did.
"""

from sqlalchemy import func

from app.models import Step

ERROR_TYPES = ("SideEffectBlocked", "ToolLimitExceeded")

was_blocked = func.coalesce(Step.error["type"].astext, "").in_(ERROR_TYPES)  # the same, for a query


def is_blocked(step: Step) -> bool:
    return (step.error or {}).get("type") in ERROR_TYPES
