"""Deterministic failure signatures. Only a match here can mark a root cause `confirmed`.

Each signature is a small pure function over the stored trace: it either recognises one specific,
checkable failure pattern or returns None. A match names the facts that satisfy it.
"""

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.models import Step
from app.services.anomaly.blocked import is_blocked
from app.services.anomaly.thresholds import REPEATED_STEP_LIMIT
from app.services.investigation.context import InvestigationContext
from app.services.investigation.facts import (
    MAX_EVIDENCE_PER_FACT,
    FactSet,
    error_text,
    http_status_in,
    step_label,
)


@dataclass(frozen=True)
class SignatureMatch:
    signature: str
    statement: str  # the root cause, in words
    reasoning: str  # the condition the signature checks and how the facts satisfy it
    supporting_fact_ids: list[str]
    step_ids: list[str]
    action: str  # recommended next action
    rationale: str


def _missing_key(message: str) -> str | int | None:
    """The key a KeyError names. Python renders it as repr(key): "'results'" or 3."""
    try:
        key = ast.literal_eval(message)
    except (ValueError, SyntaxError):
        return None
    return key if isinstance(key, str | int) and not isinstance(key, bool) else None


def _nearest_tool_output_before(context: InvestigationContext, step: Step) -> Step | None:
    earlier = [
        s for s in context.steps if s.ordinal < step.ordinal and s.tool_name and s.status == "completed"
    ]
    return earlier[-1] if earlier else None


def _was_given(step: Step, output: Any) -> bool:
    """Whether the step's recorded input holds that output, or the list of its keys.

    Without that, two steps that follow each other may have nothing to do with each other.
    """
    if not output:
        return False
    keys = sorted(output) if isinstance(output, dict) else None
    waiting = [step.input]
    while waiting:
        value = waiting.pop()
        if value == output:
            return True
        if isinstance(value, dict):
            waiting.extend(value.values())
        elif isinstance(value, list):
            if keys and all(isinstance(item, str) for item in value) and sorted(value) == keys:
                return True
            waiting.extend(value)
    return False


def _is_from_the_environment(error: dict[str, Any]) -> bool:
    """os.environ["X"] raises a KeyError, too, but inside Python's own os module."""
    frames = re.findall(r'^ *File "([^"]+)", line', error.get("stacktrace") or "", re.MULTILINE)
    return bool(frames) and (frames[-1] == "<frozen os>" or frames[-1].replace("\\", "/").endswith("/os.py"))


def missing_key_in_upstream_output(context: InvestigationContext, facts: FactSet) -> SignatureMatch | None:
    """The failing step was given the nearest preceding tool output, which has no key k, and raised KeyError(k)."""
    step = facts.failing_step
    if step is None or step.status != "failed" or step.error.get("type") != "KeyError":
        return None
    key = _missing_key(step.error.get("message", ""))
    upstream = _nearest_tool_output_before(context, step)
    if key is None or upstream is None or not isinstance(upstream.output, dict):
        return None
    if upstream.output.get("_truncated") is True or key in upstream.output:
        return None  # a truncated output cannot prove the key is absent
    if not _was_given(step, upstream.output) or _is_from_the_environment(step.error):
        return None
    keys = ", ".join(sorted(upstream.output)) or "(none)"
    return SignatureMatch(
        signature="missing_key_in_upstream_output",
        statement=(
            f"{step_label(step)} failed because the key {key!r} was missing. The output of the last completed "
            f"tool call before it, {step_label(upstream)} (tool {upstream.tool_name}), has no such key. Its keys are: {keys}."
        ),
        reasoning=(
            f"Signature missing_key_in_upstream_output: the failing step raised KeyError for {key!r} and the "
            f"output of the last completed tool call before it has no key {key!r}. The failing step's recorded "
            "input shows that it was given this output. All of it is read directly from the recorded steps. It "
            "does not show whether the output ever had the key."
        ),
        supporting_fact_ids=facts.cite("failing_step", f"output:{upstream.id}"),
        step_ids=[upstream.id, step.id],
        action=(
            f"Check where {step.name} reads the key {key!r}. If it is in the output of {upstream.tool_name} "
            f"(keys: {keys}), make {step.name} handle that shape, or pin the response format of "
            f"{upstream.tool_name}."
        ),
        rationale=(
            f"{step.name} needed the key {key!r}, and the recorded output of {upstream.tool_name} does not have it."
        ),
    )


def retry_exhaustion(context: InvestigationContext, facts: FactSet) -> SignatureMatch | None:
    """The final attempt of a retried step failed, and the execution failed.

    Only the attempts since the step last completed count: an agent that works through a list calls the same
    tool for every item.
    """
    step = facts.failing_step
    if step is None or step.status != "failed" or step.attempt < 2 or context.execution.status != "failed":
        return None
    if is_blocked(step):
        return None  # a pause refused the call, so this attempt never ran
    calls = [s for s in context.steps if s.name == step.name and not is_blocked(s)]
    last_completed = max((i for i, s in enumerate(calls) if s.status == "completed"), default=-1)
    attempts = calls[last_completed + 1 :]
    if len(attempts) < 2 or attempts[-1] is not step:
        return None
    since = " since it last completed" if last_completed >= 0 else ""
    return SignatureMatch(
        signature="retry_exhaustion",
        statement=(
            f"{step.name} failed on all {len(attempts)} attempts{since}; the last one ({step_label(step)}) failed "
            f"with {error_text(step.error)}, and the execution failed."
        ),
        reasoning=(
            f"Signature retry_exhaustion: the step was retried, no attempt{since} completed, and the final attempt "
            f"(attempt {step.attempt}) failed. The attempt history is read from the recorded steps."
        ),
        supporting_fact_ids=facts.cite(f"retry:{step.name}", "failing_step"),
        step_ids=[s.id for s in attempts[-MAX_EVIDENCE_PER_FACT:]],
        action=(
            f"Find out why {step.name} keeps failing before raising its retry budget; "
            "add backoff between attempts."
        ),
        rationale=f"Every one of the {len(attempts)} attempts{since} failed, so retrying alone did not help.",
    )


def tool_http_error(context: InvestigationContext, facts: FactSet) -> SignatureMatch | None:
    """The last tool call up to the failing step reported an HTTP status >= 400, and the execution failed.

    Only the most recent tool call counts: an HTTP error that a later attempt recovered from is not
    what a subsequent, unrelated failure should be blamed on. If a later step failed, the record has to link the
    two: its error names the same status, or it was given the tool's output.
    """
    failing = facts.failing_step
    if failing is None or failing.status != "failed" or context.execution.status != "failed":
        return None
    tool_steps = [s for s in context.steps if s.tool_name and s.ordinal <= failing.ordinal]
    if not tool_steps or tool_steps[-1].id not in facts.http_statuses:
        return None
    tool_step = tool_steps[-1]
    status = facts.http_statuses[tool_step.id]
    if (
        tool_step is not failing
        and http_status_in(failing.error or {}) != status
        and not _was_given(failing, tool_step.output)
    ):
        return None
    if tool_step is failing:
        statement = f"{step_label(tool_step)} (tool {tool_step.tool_name}) failed with HTTP status {status}."
    else:
        statement = (
            f"{step_label(tool_step)} (tool {tool_step.tool_name}) reported HTTP status {status}, and the "
            f"later {step_label(failing)} then failed with {error_text(failing.error)}."
        )
    return SignatureMatch(
        signature="tool_http_error",
        statement=statement,
        reasoning=(
            "Signature tool_http_error: the last tool call up to the failing step recorded an HTTP status of "
            "400 or above in its output or error, and that step failed the execution, or a later one did that "
            "names the same status in its error or was given the tool's output."
        ),
        supporting_fact_ids=facts.cite(f"http:{tool_step.id}", "failing_step"),
        step_ids=list(dict.fromkeys([tool_step.id, failing.id])),
        action=(
            f"Handle HTTP {status} from {tool_step.tool_name} explicitly: retry with backoff if it is "
            "transient, "
            "otherwise stop with a clear error before later steps run on a bad response."
        ),
        rationale=f"The run continued or failed on an HTTP {status} response from {tool_step.tool_name}.",
    )


def stuck_in_loop(context: InvestigationContext, facts: FactSet) -> SignatureMatch | None:
    """The run failed or timed out while it was still repeating one step with the same input."""
    loop = context.loop
    if loop is None:
        return None
    ended = "failed" if context.execution.status == "failed" else "timed out"
    last = next(step for step in context.steps if step.id == loop.last_id)
    declare, failure = "", ""
    if last.status == "failed":
        failure = f" The last of them failed with {error_text(last.error)}."
    elif last.tool_name:
        declare = f" If {loop.name} is meant to be called again and again, declare it with may_repeat=True."
    return SignatureMatch(
        signature="stuck_in_loop",
        statement=(
            f"The run was repeating {loop.name} when it {ended}: {loop.count} times with the same input, from "
            f"step {loop.first_ordinal} to step {loop.last_ordinal}, with no new tool call in between."
        ),
        reasoning=(
            "Signature stuck_in_loop: the same step with the same input ran at least "
            f"{REPEATED_STEP_LIMIT} times since the run's last new tool call, and the run was still doing so "
            "at its end. The count is read from the recorded steps. It does not show why the agent repeated "
            "itself."
        ),
        supporting_fact_ids=facts.cite("loop", "anomaly:repeated_step"),
        step_ids=[loop.first_id, loop.last_id],
        action=(
            f"Make the agent stop, or do something else, when {loop.name} gets the same input again and "
            f"again.{declare}"
        ),
        rationale=(
            f"{loop.name} ran {loop.count} times with the same input, and the run called no new tool in "
            f"between.{failure}"
        ),
    )


def timeout_in_step(context: InvestigationContext, facts: FactSet) -> SignatureMatch | None:
    """The execution timed out while a step was still running."""
    step = facts.failing_step
    if context.execution.status != "timed_out" or step is None or step.status != "running":
        return None
    later = context.late.ended.get(step.id) if context.late else None
    action = (
        f"If {step.name} can take this long, raise the run's config.timeout_ms. If not, give it a timeout of "
        "its own, so that it fails with an error."
    )
    rationale = (
        f"{step.name} had started and reported nothing more by then. That does not show whether it was stuck "
        "or only slow."
    )
    if later is not None:
        rationale = (
            f"{step.name} {later.status} {later.duration_ms} ms after it had started, and Ghostwatch heard of "
            "it only after the timeout."
        )
        if later.status == "completed":
            rationale += " So it was not stuck: it was slow, or its report was."
        else:  # it may have been stuck until something else ended it
            action = f"Find out why {step.name} failed: {error_text(later.error)}."
    return SignatureMatch(
        signature="timeout_in_step",
        statement=f"{step_label(step)} had not reported its end when the execution timed out.",
        reasoning=(
            "Signature timeout_in_step: the execution's status is timed_out, and at the timeout a step that "
            "had started had no completion or failure event."
        ),
        supporting_fact_ids=facts.cite(
            "failing_step", "anomaly:stale_execution", *(["late_report"] if later else [])
        ),
        step_ids=[step.id],
        action=action,
        rationale=rationale,
    )


def ghost_completion(context: InvestigationContext, facts: FactSet) -> SignatureMatch | None:
    """The ghost_completion anomaly was raised: the agent reported success the recorded steps contradict."""
    anomaly = next((a for a in context.anomalies if a.type == "ghost_completion"), None)
    if anomaly is None:
        return None
    step_ids = [item["ref_id"] for item in anomaly.evidence if item["kind"] == "step" and item["ref_id"]]
    return SignatureMatch(
        signature="ghost_completion",
        statement=(
            f"The agent reported the run as completed, but the recorded steps contradict it: {anomaly.title}."
        ),
        reasoning=(
            "Signature ghost_completion: the execution's status is completed and the deterministic "
            "ghost_completion rule fired (a step still running, an expected step with no completed step, "
            "or no steps at all)."
        ),
        supporting_fact_ids=facts.cite("anomaly:ghost_completion", "expected_steps", "running_steps"),
        step_ids=list(dict.fromkeys(step_ids)),
        action=(
            "Make the agent fail the run when a required step does not complete, instead of reporting "
            "success; "
            "check for errors that are caught and ignored before the missing step."
        ),
        rationale=(
            "The run's reported outcome and its recorded steps disagree, so the reported outcome is not "
            "trustworthy."
        ),
    )


# Order matters: the first match is the root cause, later matches are listed as further hypotheses.
SIGNATURES: tuple[Callable[[InvestigationContext, FactSet], SignatureMatch | None], ...] = (
    missing_key_in_upstream_output,
    retry_exhaustion,
    tool_http_error,
    stuck_in_loop,
    timeout_in_step,
    ghost_completion,
)


def match_signatures(context: InvestigationContext, facts: FactSet) -> list[SignatureMatch]:
    return [match for signature in SIGNATURES if (match := signature(context, facts)) is not None]
