"""Calls that a pause refused.

The step fails with SideEffectBlocked, but its tool never ran. That is the pause doing its job, and it says
nothing about the tool or the agent. So the rules about failures, retries and repeats leave these steps out.
The SDK doesn't count them as failed attempts either, but older versions of it did.
"""

from sqlalchemy import func

from app.models import Step

ERROR_TYPE = "SideEffectBlocked"

was_blocked = func.coalesce(Step.error["type"].astext, "") == ERROR_TYPE  # the same, for a query


def is_blocked(step: Step) -> bool:
    return (step.error or {}).get("type") == ERROR_TYPE
