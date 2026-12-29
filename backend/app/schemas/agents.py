"""Contract §3: Agents."""

from typing import Annotated

from pydantic import StringConstraints

from app.schemas.common import AgentId, ContractModel, ExecutionId, IngestedModel, Json, StepId, Timestamp
from app.schemas.enums import AgentHealth, LimitSuggestionReason
from app.schemas.executions import ExecutionSummary

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+$", max_length=100)]
Name = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class AgentStats(ContractModel):
    total_executions: int
    completed: int
    failed: int
    timed_out: int
    running: int
    success_rate: float | None
    avg_duration_ms: int | None
    open_anomalies: int
    last_execution: ExecutionSummary | None
    health: AgentHealth


class Agent(ContractModel):
    id: AgentId
    name: str
    slug: str
    description: str | None
    framework: str | None
    metadata: dict[str, Json]
    created_at: Timestamp
    stats: AgentStats


class BacktestGroup(ContractModel):
    """The calls of one tool in some of the agent's runs."""

    runs: int  # that called the tool
    calls: int
    blocked: int  # calls that the limit would have stopped
    not_checked: int  # calls whose value can't be told from what is stored
    runs_blocked: int  # runs with at least one blocked call
    highest: (
        float | None
    )  # the highest value; null if there is none, or if it is beyond what JSON readers take


class BacktestRun(ContractModel):
    """A run in which the limit would have stopped a call."""

    execution_id: ExecutionId
    started_at: Timestamp
    good: bool
    blocked: int
    highest: float | None


class LimitBacktest(ContractModel):
    tool_name: str
    field: str
    max_value: float
    good: BacktestGroup
    other: BacktestGroup
    runs: list[BacktestRun]


class LimitSuggestion(ContractModel):
    """A limit that would have stopped a call of this run, and no call of the earlier good runs."""

    step_id: StepId  # the call with the highest value
    observed: float | None  # that value; null if it is beyond what JSON readers take
    code: str  # for `@gw.tool(limits=[...])`
    backtest: LimitBacktest


class LimitSuggestions(ContractModel):
    suggestions: list[LimitSuggestion]
    reason: LimitSuggestionReason | None  # why there is none; null if there is one


class AgentUpsert(IngestedModel):
    """Body of POST /agents. Fields left out of an update keep their stored value."""

    name: Name
    slug: Slug
    description: str | None = None
    framework: str | None = None
    metadata: dict[str, Json] | None = None
