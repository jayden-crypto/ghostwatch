"""The eleven deterministic anomaly rules.

Each rule is a pure function of stored data. It returns a draft, or None when it does not fire.
Explanations are templates that state the observed value, the baseline figures and the threshold
formula. Evidence items point at real rows and copy their values: nothing here is generated.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.models import Execution, Step
from app.services.anomaly import thresholds as t
from app.services.anomaly.baseline import NOTHING_UNCOUNTED, Baseline, RecentRun, UncountedTime
from app.services.anomaly.blocked import is_blocked
from app.services.anomaly.limits import limit_passed, steps_over_a_limit, was_stopped, what_happened, why
from app.services.anomaly.repeats import Repeat
from app.services.evidence import evidence_item as _evidence
from app.services.executions import tokens_total
from app.timeutil import format_timestamp


@dataclass(frozen=True)
class AnomalyDraft:
    type: str
    severity: str
    title: str
    explanation: str
    evidence: list[dict[str, Any]]
    version: int = 1  # goes up when the rule's definition changes
    # The names of everything it is about, also what the title and the evidence have no room for. It is not
    # stored. It tells the same problem in the next run from a new one (engine.has_new_problem).
    about: frozenset[str] = frozenset()

    @property
    def rule_id(self) -> str:
        return f"{self.type}.v{self.version}"


@dataclass(frozen=True)
class StaleInfo:
    """Set by the sweeper when it times out an execution that stopped giving signs of life."""

    last_event_at: datetime
    timeout_ms: int
    idle_ms: int  # since the last event or, for a run that was held, since the last poll if that is later
    held: bool = False  # paused, and held at a checkpoint
    last_poll_at: datetime | None = None


@dataclass(frozen=True)
class SoFar:
    """What a run that is still going has used up to now. The execution gets its totals only when it ends."""

    tokens: int | None  # of the steps that have ended
    duration_ms: int | None  # None if people can pause the run: how long it waited is only known at its end


@dataclass(frozen=True)
class RuleInput:
    """Everything a rule may look at. A run that is still going is checked without the agent's recent runs."""

    execution: Execution
    steps: Sequence[Step]
    baseline: Baseline = field(default_factory=Baseline)
    recent_runs: Sequence[RecentRun] = ()  # newest first; the first one is this execution
    agent_slug: str = ""
    stale: StaleInfo | None = None
    uncounted: UncountedTime = NOTHING_UNCOUNTED
    repeat: Repeat | None = None
    older_tools: frozenset[str] = frozenset()  # not in the baseline, but used by an earlier normal run
    so_far: SoFar | None = None  # only for a run that is still going

    @property
    def tokens(self) -> int | None:
        return self.so_far.tokens if self.so_far else tokens_total(self.execution)

    @property
    def own_duration_ms(self) -> int | None:
        """How long the run took. Waiting for people is not the agent's own time."""
        if self.so_far:
            return self.so_far.duration_ms
        duration = self.execution.duration_ms
        return None if duration is None else max(duration - self.uncounted.total_ms, 0)

    @property
    def limits(self) -> dict[str, int]:
        """config.limits. Older runs may have anything under that key: it was a free-form extra."""
        declared = self.execution.config.get("limits")
        if not isinstance(declared, dict):
            return {}
        return {name: value for name in LIMITS if type(value := declared.get(name)) is int and value > 0}


# What each limit in config.limits is compared with: the field of the execution, and how to say it.
LIMITS = {
    "max_steps": ("step_count", "steps"),
    "max_tokens": ("tokens_total", "tokens"),
    "max_duration_ms": ("duration_ms", "ms"),
}


def _number(value: float) -> str:
    """12,400 for whole numbers, 12,400.5 otherwise."""
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def _plural(count: int, noun: str, plural: str | None = None) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {plural or noun + 's'}"


def _uncounted_text(uncounted: UncountedTime) -> str:
    """How the explanation names what was taken out of a duration. Empty if nothing was."""
    parts = []
    if uncounted.paused_ms:
        parts.append(f"{_number(uncounted.paused_ms)} ms were paused")
    if uncounted.wait_ms:
        parts.append(f"{_number(uncounted.wait_ms)} ms were before its first step")
    if not parts:
        return ""
    ending = ". Neither is counted" if len(parts) == 2 else " and are not counted"
    return f", of which {' and '.join(parts)}{ending}"


def _with_uncounted(field: str, observed: int, uncounted: UncountedTime) -> int | dict[str, int]:
    """An observed value as evidence. If time was taken out of it, the parts are shown."""
    if not uncounted.total_ms:
        return observed
    total = observed + uncounted.total_ms
    return {field: total, "paused_ms": uncounted.paused_ms, "wait_ms": uncounted.wait_ms}


def _step_label(step: Step) -> str:
    attempt = f" (attempt {step.attempt})" if step.attempt > 1 else ""
    return f"Step {step.ordinal} {step.name}{attempt}"


def _failed_step_evidence(step: Step) -> dict[str, Any]:
    error = step.error or {}
    return _evidence(
        "step",
        f"{_step_label(step)} failed",
        ref_id=step.id,
        field="error.message",
        observed=error.get("message"),
        excerpt=error.get("message"),
    )


def _spike(
    *,
    anomaly_type: str,
    quantity: str,
    unit: str,
    field: str,
    observed: int,
    values: list[int],
    median: float,
    p95: int,
    median_factor: float,
    p95_factor: float,
    high_factor: float,
    accepted: int | None,
    rule_input: RuleInput,
    uncounted: UncountedTime = NOTHING_UNCOUNTED,
    version: int,
) -> AnomalyDraft | None:
    """`observed` is compared with the baseline. `uncounted` is what was already taken out of it.

    `accepted` is the largest value in the baseline that a person has marked as expected.
    """
    threshold = max(median_factor * median, p95_factor * p95, t.EXPECTED_SPIKE_FACTOR * (accepted or 0))
    if observed <= threshold:
        return None
    severity = "high" if observed > high_factor * median else "medium"
    p95_term = "p95" if p95_factor == 1 else f"{_number(p95_factor)}× p95"
    accepted_term = (
        f", {_number(t.EXPECTED_SPIKE_FACTOR)}× the {_number(accepted)} {unit} marked as expected"
        if accepted
        else ""
    )
    title = (
        f"{quantity.capitalize()} {observed / median:.1f}× above baseline"
        if median > 0
        else f"{quantity.capitalize()} above a zero baseline"
    )
    verb = "took" if unit == "ms" else "used"
    total = observed + uncounted.total_ms
    return AnomalyDraft(
        type=anomaly_type,
        version=version,
        severity=severity,
        title=title,
        explanation=(
            f"Execution {verb} {_number(total)} {unit}{_uncounted_text(uncounted)}. "
            f"Baseline median for {rule_input.agent_slug} is "
            f"{_number(median)} {unit} over {_plural(len(values), 'run')} (p95 {_number(p95)} {unit}). "
            f"Rule fires above max({_number(median_factor)}× median, {p95_term}{accepted_term}) = "
            f"{_number(threshold)} {unit}. "
            f"Severity is high above {_number(high_factor)}× median = {_number(high_factor * median)} {unit}."
        ),
        evidence=[
            _evidence(
                "execution",
                f"{quantity.capitalize()} of this execution",
                ref_id=rule_input.execution.id,
                field=field,
                observed=_with_uncounted(field, observed, uncounted),
                expected=threshold,
            ),
            _evidence(
                "baseline",
                f"Baseline {quantity} over {_plural(len(values), 'completed run')}",
                field=field,
                observed={"median": median, "p95": p95, "runs": len(values)},
            ),
        ],
    )


def duration_spike(rule_input: RuleInput) -> AnomalyDraft | None:
    duration, baseline = rule_input.own_duration_ms, rule_input.baseline
    if duration is None or not baseline.is_sufficient:
        return None
    return _spike(
        anomaly_type="duration_spike",
        quantity="duration",
        unit="ms",
        field="duration_ms",
        observed=duration,
        values=baseline.durations_ms,
        median=baseline.duration_median,
        p95=baseline.duration_p95,
        median_factor=t.DURATION_SPIKE_MEDIAN_FACTOR,
        p95_factor=t.DURATION_SPIKE_P95_FACTOR,
        high_factor=t.DURATION_SPIKE_HIGH_MEDIAN_FACTOR,
        accepted=baseline.expected_duration_ms,
        rule_input=rule_input,
        uncounted=rule_input.uncounted,
        version=4,
    )


def token_spike(rule_input: RuleInput) -> AnomalyDraft | None:
    total, baseline = rule_input.tokens, rule_input.baseline
    if total is None or not baseline.has_token_baseline:
        return None
    return _spike(
        anomaly_type="token_spike",
        quantity="token usage",
        unit="tokens",
        field="tokens_total",
        observed=total,
        values=baseline.token_totals,
        median=baseline.token_median,
        p95=baseline.token_p95,
        median_factor=t.TOKEN_SPIKE_MEDIAN_FACTOR,
        p95_factor=t.TOKEN_SPIKE_P95_FACTOR,
        high_factor=t.TOKEN_SPIKE_HIGH_MEDIAN_FACTOR,
        accepted=baseline.expected_tokens,
        rule_input=rule_input,
        version=2,
    )


def _others(what: str, names: Sequence[str]) -> str:
    """The end of an explanation that describes only one of several tools or steps. Empty if it is the only one."""
    return f" {what}: {', '.join(names)}." if names else ""


def repeated_tool_failure(rule_input: RuleInput) -> AnomalyDraft | None:
    failed_steps = [
        step
        for step in rule_input.steps
        if step.status == "failed" and step.tool_name and not is_blocked(step)
    ]
    counts = Counter(step.tool_name for step in failed_steps)

    within = sorted(tool for tool, count in counts.items() if count >= t.TOOL_FAILURES_IN_ONE_EXECUTION)
    streak = rule_input.recent_runs[: t.TOOL_FAILURE_CONSECUTIVE_EXECUTIONS]
    common: list[str] = []
    if len(streak) == t.TOOL_FAILURE_CONSECUTIVE_EXECUTIONS:
        common = sorted(frozenset.intersection(*(run.failed_tools for run in streak)))
    about = frozenset(within + common)
    if within:
        tool = within[0]
        steps = [step for step in failed_steps if step.tool_name == tool]
        return AnomalyDraft(
            type="repeated_tool_failure",
            version=3,
            severity="high",
            title=f"Tool {tool} failed {len(steps)} times in one execution"[:80],
            explanation=(
                f"Tool {tool} has {len(steps)} failed steps in this execution. Rule fires at "
                f"{t.TOOL_FAILURES_IN_ONE_EXECUTION} or more failed steps of the same tool in one execution."
                + _others("Other tools that failed that often", within[1:])
                + _others(
                    f"Tools whose last call failed in {len(streak)} executions in a row",
                    [name for name in common if name not in within],
                )
            ),
            evidence=[_failed_step_evidence(step) for step in steps[: t.MAX_EVIDENCE_ITEMS]],
            about=about,
        )

    if not common:
        return None
    tool = common[0]
    return AnomalyDraft(
        type="repeated_tool_failure",
        version=3,
        severity="high",
        title=f"Tool {tool} failed in {len(streak)} executions in a row"[:80],
        explanation=(
            f"In each of the last {len(streak)} executions of {rule_input.agent_slug}, including this one, the "
            f"last call of tool {tool} failed. Rule fires when that happens with the same tool in the agent's "
            f"last {t.TOOL_FAILURE_CONSECUTIVE_EXECUTIONS} executions. A failed call does not count if a later "
            "call of the tool worked." + _others("Other tools this is true for", common[1:])
        ),
        evidence=[
            *[_failed_step_evidence(step) for step in failed_steps if step.tool_name == tool][
                : t.MAX_EVIDENCE_ITEMS - 2
            ],
            *[
                _evidence(
                    "execution",
                    f"Earlier execution whose last {tool} call failed",
                    ref_id=run.execution_id,
                    field="status",
                    observed=run.status,
                )
                for run in streak[1:]
            ],
        ],
        about=about,
    )


def excessive_retries(rule_input: RuleInput) -> AnomalyDraft | None:
    retried = [step for step in rule_input.steps if step.attempt > 1 and not is_blocked(step)]
    highest = max((step.attempt for step in retried), default=1)
    total = sum(step.attempt - 1 for step in retried)
    if highest < t.RETRY_ATTEMPT_LIMIT and total < t.RETRY_TOTAL_LIMIT:
        return None
    return AnomalyDraft(
        type="excessive_retries",
        version=2,
        severity="medium",
        title=f"{_plural(len(retried), 'retried step')}, highest attempt {highest}",
        explanation=(
            f"The highest attempt number in this execution is {highest} and the sum of (attempt - 1) over "
            f"all steps is {total}. Rule fires when any step has attempt >= {t.RETRY_ATTEMPT_LIMIT} or the "
            f"sum is >= {t.RETRY_TOTAL_LIMIT}."
        ),
        evidence=[
            _evidence(
                "step",
                f"{_step_label(step)} is a retry",
                ref_id=step.id,
                field="attempt",
                observed=step.attempt,
                expected=f"below {t.RETRY_ATTEMPT_LIMIT}",
            )
            for step in sorted(retried, key=lambda step: (-step.attempt, step.ordinal))[
                : t.MAX_EVIDENCE_ITEMS
            ]
        ],
    )


def repeated_timeouts(rule_input: RuleInput) -> AnomalyDraft | None:
    window = rule_input.recent_runs[: t.TIMEOUTS_WINDOW]
    timed_out = [run for run in window if run.status == "timed_out"]
    # Raised on the execution that is itself a timeout, so a later healthy run does not re-raise it.
    if rule_input.execution.status != "timed_out" or len(timed_out) < t.TIMEOUTS_LIMIT:
        return None
    return AnomalyDraft(
        type="repeated_timeouts",
        severity="high",
        title=f"{len(timed_out)} of the last {len(window)} executions timed out",
        explanation=(
            f"{len(timed_out)} of the last {len(window)} executions of {rule_input.agent_slug} timed out, "
            f"including this one. Rule fires at {t.TIMEOUTS_LIMIT} or more timeouts in the agent's last "
            f"{t.TIMEOUTS_WINDOW} executions."
        ),
        evidence=[
            _evidence(
                "execution",
                "This execution timed out"
                if run.execution_id == rule_input.execution.id
                else "Earlier timed-out execution",
                ref_id=run.execution_id,
                field="status",
                observed="timed_out",
            )
            for run in timed_out
        ],
    )


def ghost_completion(rule_input: RuleInput) -> AnomalyDraft | None:
    """The agent says it finished; the recorded steps say it did not."""
    execution, steps = rule_input.execution, rule_input.steps
    if execution.status != "completed":
        return None
    reasons: list[str] = []
    evidence: list[dict[str, Any]] = []

    if not steps:
        reasons.append("no steps were recorded")
        evidence.append(
            _evidence(
                "execution",
                "Execution completed without recording any step",
                ref_id=execution.id,
                field="step_count",
                observed=0,
                expected="at least 1",
            )
        )

    completed_names = [step.name for step in steps if step.status == "completed"]
    expected_steps = execution.config.get("expected_steps") or []
    missing = [name for name in dict.fromkeys(expected_steps) if name not in completed_names]
    for name in missing:
        attempts = [step for step in steps if step.name == name]
        if attempts:
            last = attempts[-1]
            evidence.append(
                _evidence(
                    "step",
                    f"Expected step {name} never completed (last seen as {last.status})",
                    ref_id=last.id,
                    field="status",
                    observed=last.status,
                    expected="completed",
                )
            )
        else:
            evidence.append(
                _evidence(
                    "execution",
                    f"Expected step {name} never started",
                    ref_id=execution.id,
                    field="config.expected_steps",
                    observed=list(dict.fromkeys(completed_names)),
                    expected=expected_steps,
                )
            )
    if missing:
        reasons.append(f"expected {_plural(len(missing), 'step')} never completed: {', '.join(missing)}")

    running = [step for step in steps if step.status == "running"]
    for step in running:
        evidence.append(
            _evidence(
                "step",
                f"{_step_label(step)} was still running when the execution completed",
                ref_id=step.id,
                field="status",
                observed="running",
                expected="completed",
            )
        )
    if running:
        reasons.append(
            f"{_plural(len(running), 'step')} still running: {', '.join(step.name for step in running)}"
        )

    if not reasons:
        return None
    if missing:
        title = f"Reported completed, but {missing[0]} never completed"
    elif running:
        title = f"Reported completed while {running[0].name} was still running"
    else:
        title = "Reported completed without recording any step"
    return AnomalyDraft(
        type="ghost_completion",
        severity="critical",
        title=title if len(title) <= 80 else "Reported completed, but the recorded steps do not show it",
        explanation=(
            f"The execution reported status completed, but {'; '.join(reasons)}. Rule fires when a completed "
            "execution has a step still running, an expected step (config.expected_steps) with no completed "
            "step, or no steps at all."
        ),
        evidence=evidence[: t.MAX_EVIDENCE_ITEMS],
        about=frozenset(
            [*missing, *(step.name for step in running), *([] if steps else ["no steps at all"])]
        ),
    )


def stale_execution(rule_input: RuleInput) -> AnomalyDraft | None:
    stale = rule_input.stale
    if stale is None:
        return None
    was, sign = "running", "event"
    seen = f"last event received at {format_timestamp(stale.last_event_at)}"
    observed = {"last_event_at": format_timestamp(stale.last_event_at), "idle_ms": stale.idle_ms}
    if stale.held:
        # A held agent has nothing to report, so its SDK's polls count as well.
        last_poll_at = format_timestamp(stale.last_poll_at) if stale.last_poll_at else None
        was, sign = "paused", "event or command poll"
        seen += f", last poll at {last_poll_at}" if last_poll_at else ", no poll received"
        observed["last_poll_at"] = last_poll_at
    return AnomalyDraft(
        type="stale_execution",
        version=2,
        severity="high",
        title=f"No {sign} for {_number(stale.idle_ms)} ms; marked timed out",
        explanation=(
            f"The execution was {was} and sent no {sign} for {_number(stale.idle_ms)} ms "
            f"({seen}). Rule fires after config.timeout_ms = "
            f"{_number(stale.timeout_ms)} ms without an {sign}; Ghostwatch then marked the execution "
            "timed_out."
        ),
        evidence=[
            _evidence(
                "execution",
                f"Time since the last {sign} was received",
                ref_id=rule_input.execution.id,
                field="last_event_at",
                observed=observed,
                expected={"timeout_ms": stale.timeout_ms},
            )
        ],
    )


def _may_have_side_effects(step: Step) -> bool:
    """As in the SDK: a tool call that doesn't declare `side_effects=False` counts as having them."""
    return step.type == "tool_call" and (step.metadata_ or {}).get("side_effects") is not False


def unexpected_pattern(rule_input: RuleInput) -> AnomalyDraft | None:
    baseline, steps = rule_input.baseline, rule_input.steps
    if not baseline.is_sufficient:
        return None
    reasons: list[str] = []
    evidence: list[dict[str, Any]] = []

    new_tool_steps = [step for step in steps if step.tool_name and step.tool_name not in baseline.tool_names]
    alarming = {
        step.tool_name
        for step in new_tool_steps
        if _may_have_side_effects(step) and step.tool_name not in rule_input.older_tools
    }
    new_tool_steps.sort(key=lambda step: step.tool_name not in alarming)  # the alarming ones first
    new_tools = list(dict.fromkeys(step.tool_name for step in new_tool_steps))
    if new_tools:
        reasons.append(
            f"it called {_plural(len(new_tools), 'tool')} never seen in the baseline: {', '.join(new_tools)} "
            f"(baseline tools: {', '.join(sorted(baseline.tool_names)) or 'none'})"
        )
        seen: set[str] = set()
        for step in new_tool_steps:
            if step.tool_name not in seen:
                seen.add(step.tool_name)
                evidence.append(
                    _evidence(
                        "step",
                        f"{_step_label(step)} calls a tool not seen in the baseline",
                        ref_id=step.id,
                        field="tool_name",
                        observed=step.tool_name,
                        expected=sorted(baseline.tool_names),
                    )
                )

    step_limit = t.STEP_COUNT_FACTOR * baseline.max_step_count
    step_count = rule_input.execution.step_count
    if step_count > step_limit:
        reasons.append(
            f"it recorded {_plural(step_count, 'step')}, above {t.STEP_COUNT_FACTOR}× the largest baseline "
            f"step count ({baseline.max_step_count}) = {step_limit}"
        )
        evidence.append(
            _evidence(
                "execution",
                "Number of steps in this execution",
                ref_id=rule_input.execution.id,
                field="step_count",
                observed=step_count,
                expected=step_limit,
            )
        )

    completed = list(dict.fromkeys(step.name for step in steps if step.status == "completed"))
    declared = rule_input.execution.config.get("expected_steps") or []  # ghost_completion looks after these
    missing = sorted(baseline.usual_steps.difference(completed, declared))
    if missing:
        reasons.append(
            f"it completed without {_plural(len(missing), 'step')} that completed in every one of them: "
            f"{', '.join(missing)}"
        )
    for name in missing:
        tried = [step for step in steps if step.name == name]
        evidence.append(
            _evidence(
                "step",
                f"{_step_label(tried[-1])} never completed, but did in every baseline run",
                ref_id=tried[-1].id,
                field="status",
                observed=tried[-1].status,
                expected="completed",
            )
            if tried
            else _evidence(
                "execution",
                f"Step {name} never started, but completed in every baseline run",
                ref_id=rule_input.execution.id,
                field="steps",
                observed=completed,
                expected=sorted(baseline.usual_steps),
            )
        )

    if not reasons:
        return None
    if new_tools:
        title = f"New tool in this run: {new_tools[0]}"
    elif step_count > step_limit:
        title = f"{step_count} steps, baseline maximum is {baseline.max_step_count}"
    else:
        title = f"Usual step missing: {missing[0]}"
    return AnomalyDraft(
        type="unexpected_pattern",
        severity="high" if alarming else "low",
        title=title if len(title) <= 80 else "Step pattern differs from the baseline",
        explanation=(
            f"Compared with the {_plural(baseline.runs, 'completed run')} of {rule_input.agent_slug} in its baseline, "
            f"{' and '.join(reasons)}. Rule fires on a tool never seen in the baseline, on step_count above "
            f"{t.STEP_COUNT_FACTOR}× the baseline maximum and, from {t.USUAL_STEP_MIN_RUNS} baseline runs on, "
            "on a missing step that completed in all of them."
            + (
                " Declare a step in config.expected_steps if no run may complete without it."
                if missing
                else ""
            )
            + (
                f" Severity is high because no earlier normal run used {', '.join(sorted(alarming))}, and nothing "
                "declares it free of side effects. Mark this as expected if the agent is meant to use it."
                if alarming
                else ""
            )
        ),
        evidence=evidence[: t.MAX_EVIDENCE_ITEMS],
        version=3,
        about=frozenset(alarming),  # the rest is no reason for an investigation
    )


def repeated_step(rule_input: RuleInput) -> AnomalyDraft | None:
    """The agent does the same thing again and again and nothing new in between."""
    repeat = rule_input.repeat
    if repeat is None or repeat.count < t.REPEATED_STEP_LIMIT:
        return None
    title = f"{repeat.name} repeated {repeat.count} times with the same input"
    return AnomalyDraft(
        type="repeated_step",
        severity="high",
        title=title if len(title) <= 80 else f"One step repeated {repeat.count} times with the same input",
        explanation=(
            f"Step {repeat.name} ran {repeat.count} times with the same input, from step "
            f"{repeat.first_ordinal} to step {repeat.last_ordinal}, and the run made no new tool call in "
            f"between. Rule fires at {t.REPEATED_STEP_LIMIT} or more. Tools declared with may_repeat and "
            "calls blocked by a pause are not counted."
            + _others("Other steps repeated that often", sorted(repeat.looping - {repeat.name}))
        ),
        evidence=[
            _evidence(
                "metric",
                f"Times {repeat.name} ran with the same input",
                field="input",
                observed=repeat.count,
                expected=f"below {t.REPEATED_STEP_LIMIT}",
                excerpt=repeat.input_excerpt,
            ),
            _evidence(
                "step",
                f"Step {repeat.first_ordinal} {repeat.name}: the first of them",
                ref_id=repeat.first_id,
                field="ordinal",
                observed=repeat.first_ordinal,
            ),
            _evidence(
                "step",
                f"Step {repeat.last_ordinal} {repeat.name}: the last of them",
                ref_id=repeat.last_id,
                field="ordinal",
                observed=repeat.last_ordinal,
            ),
        ],
        about=repeat.looping,
    )


def run_limit_exceeded(rule_input: RuleInput) -> AnomalyDraft | None:
    """The run went over a limit it declared itself or, if it declared none, over the default ceiling."""
    declared = rule_input.limits
    used = {
        "max_steps": rule_input.execution.step_count,
        "max_tokens": rule_input.tokens,
        "max_duration_ms": rule_input.own_duration_ms,
    }
    limits = declared or {"max_steps": t.DEFAULT_MAX_STEPS}
    exceeded = [name for name, limit in limits.items() if used[name] is not None and used[name] > limit]
    if not exceeded:
        return None

    def uncounted(name: str) -> UncountedTime:
        return rule_input.uncounted if name == "max_duration_ms" else NOTHING_UNCOUNTED

    def versus(name: str) -> str:
        return f"{_number(used[name])} {LIMITS[name][1]}, limit {_number(limits[name])}"

    if declared:
        found = "; ".join(
            f"{_number(used[name] + uncounted(name).total_ms)} {LIMITS[name][1]}"
            f"{_uncounted_text(uncounted(name))} (config.limits.{name} = {_number(limits[name])})"
            for name in exceeded
        )
        explanation = (
            f"The execution went over {_plural(len(exceeded), 'limit')} that it declares: {found}. Rule fires "
            "above a limit in config.limits."
        )
    else:
        explanation = (
            f"The execution recorded {_number(used['max_steps'])} steps and declares no limits of its own. "
            f"Rule fires above {_number(t.DEFAULT_MAX_STEPS)} steps then. That is a general ceiling, so the "
            "severity is medium. Declare config.limits to set limits that fit this agent."
        )
    return AnomalyDraft(
        type="run_limit_exceeded",
        severity="high" if declared else "medium",
        title=versus(exceeded[0]),
        explanation=f"{explanation} Ghostwatch did not stop the execution.",
        evidence=[
            _evidence(
                "execution",
                f"{LIMITS[name][0]} of this execution, above {'its' if declared else 'the default'} {name}",
                ref_id=rule_input.execution.id,
                field=LIMITS[name][0],
                observed=_with_uncounted(LIMITS[name][0], used[name], uncounted(name)),
                expected=limits[name],
            )
            for name in exceeded
        ],
        about=frozenset(exceeded),
    )


def tool_limit(rule_input: RuleInput) -> AnomalyDraft | None:
    """A call went over a limit that the agent's code declares for the tool, whether or not that stopped it."""
    over = steps_over_a_limit(rule_input.steps)
    if not over:
        return None
    ran = [step for step in over if not was_stopped(step)]
    first = (ran or over)[0]  # one that ran matters more than one that was stopped
    title = f"{first.name} {'went over its limit' if ran else 'was stopped by its limit'}: {why(first)}"
    if limit_passed(first)["kind"] == "allowed_tools":
        title = f"{first.name} {what_happened(first)}"
    shown = over[: t.MAX_EVIDENCE_ITEMS]
    more = f" {len(over) - len(shown)} more calls are not listed." if len(over) > len(shown) else ""
    return AnomalyDraft(
        type="tool_limit",
        severity="high",
        title=title if len(title) <= 80 else title[:79] + "…",
        explanation=(
            f"{'. '.join(f'{_step_label(step)} {what_happened(step)}' for step in shown)}.{more} Rule fires when a "
            "call goes over a limit that the agent's code declares, or when its value can't be checked. "
            "With the mode observe the limit doesn't stop the call. With enforce it does."
        ),
        evidence=[
            _evidence(
                "step",
                f"{_step_label(step)} {what_happened(step)}",
                ref_id=step.id,
                field="metadata.limit",
                observed=limit_passed(step).get("value"),
                expected=limit_passed(step).get("limit"),
            )
            for step in shown
        ],
        about=frozenset(step.name for step in over),
    )


RULES: tuple[Callable[[RuleInput], AnomalyDraft | None], ...] = (
    duration_spike,
    token_spike,
    repeated_tool_failure,
    excessive_retries,
    repeated_timeouts,
    ghost_completion,
    stale_execution,
    unexpected_pattern,
    repeated_step,
    run_limit_exceeded,
    tool_limit,
)
BASELINE_RULES = frozenset({"duration_spike", "token_spike", "unexpected_pattern"})
# What these find is about the run as a whole, so their drafts have no `about`.
ABOUT_THE_RUN = frozenset(
    {"duration_spike", "token_spike", "excessive_retries", "repeated_timeouts", "stale_execution"}
)
# The rules that also run while the execution is still going, by the type they raise. Steps, tokens, tools and
# time only add up, so more events cannot take back what these find. What can change is the baseline, when an
# earlier run ends in the meantime: a finding then keeps the numbers it was raised with (engine._store).
# repeated_tool_failure only looks inside the execution here, because it gets no recent runs.
LIVE_RULES: dict[str, Callable[[RuleInput], AnomalyDraft | None]] = {
    rule.__name__: rule
    for rule in (
        duration_spike,
        token_spike,
        repeated_tool_failure,
        excessive_retries,
        unexpected_pattern,
        repeated_step,
        run_limit_exceeded,
        tool_limit,
    )
}
