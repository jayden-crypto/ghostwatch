"""Every threshold the anomaly rules use (contract §8), in one place so they are easy to show and tune.

The rules quote these values in their explanations, so changing a number here changes the text too.
"""

# Baseline: the agent's most recent completed executions before the one being evaluated, without
# replays, without runs that have an intervention, and without runs that have an anomaly of this severity
# or above, unless a person has marked it as expected.
KEEPS_OUT_OF_BASELINE = "medium"
BASELINE_SIZE = 20
MIN_BASELINE_RUNS = 5  # rules that need a baseline are skipped below this

# duration_spike: duration_ms - paused_ms - wait_ms > max(3 x median, 1.5 x p95); high above 5 x median.
DURATION_SPIKE_MEDIAN_FACTOR = 3
DURATION_SPIKE_P95_FACTOR = 1.5
DURATION_SPIKE_HIGH_MEDIAN_FACTOR = 5

# token_spike: tokens_total > max(2 x median, p95); high above 4 x median.
TOKEN_SPIKE_MEDIAN_FACTOR = 2
TOKEN_SPIKE_P95_FACTOR = 1
TOKEN_SPIKE_HIGH_MEDIAN_FACTOR = 4

# Both spikes: a run whose spike a person has marked as expected raises the threshold to at least this many times
# its value, for as long as it is in the baseline. One run alone moves neither the median nor the p95.
EXPECTED_SPIKE_FACTOR = 1.5

# repeated_tool_failure: >= 3 failed steps of one tool in an execution, or in each of the agent's last 3
# executions the last call of the same tool failed. So across executions a retry that worked clears the tool.
TOOL_FAILURES_IN_ONE_EXECUTION = 3
TOOL_FAILURE_CONSECUTIVE_EXECUTIONS = 3

# excessive_retries: any step with attempt >= 3, or sum of (attempt - 1) >= 5.
RETRY_ATTEMPT_LIMIT = 3
RETRY_TOTAL_LIMIT = 5

# repeated_timeouts: >= 3 of the agent's last 10 executions timed out.
TIMEOUTS_LIMIT = 3
TIMEOUTS_WINDOW = 10

# stale_execution: running with no event for config.timeout_ms; this default applies when it is null.
# While a paused run is held, its SDK's command polls count like events.
DEFAULT_TIMEOUT_MS = 300_000

# unexpected_pattern: a tool never seen before, step_count > 2 x the largest baseline step_count, or a completed
# run without a step that completed in every baseline run, if there are at least 10 of them. High for a new tool
# that may have side effects, unless an earlier normal run used it.
STEP_COUNT_FACTOR = 2
USUAL_STEP_MIN_RUNS = 10

# repeated_step: the same step this many times without a new tool call in between. Tools declared with
# may_repeat are left out. So are calls blocked by a pause, here and in the rules on failures and retries.
REPEATED_STEP_LIMIT = 10

# run_limit_exceeded: above a limit in config.limits (high). A run that declares none has this one (medium).
# In our own runs, normal agents took up to 137 steps.
DEFAULT_MAX_STEPS = 500

# How many evidence items one anomaly lists at most.
MAX_EVIDENCE_ITEMS = 10

SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
