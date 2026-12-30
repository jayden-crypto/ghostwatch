"""Contract §6: Traces."""

from app.schemas.anomalies import Anomaly
from app.schemas.common import ContractModel, ErrorInfo, ExecutionId, Json, StepId, Timestamp
from app.schemas.enums import OutcomeReason, OutcomeResult, StepStatus, StepType
from app.schemas.executions import ExecutionDetail


class Outcome(ContractModel):
    """What a tool's check saw after the call, compared with what the tool reported."""

    check: str
    result: OutcomeResult
    expected: Json
    observed: Json  # null: the check found nothing, or gave no answer
    reason: OutcomeReason | None  # only for `unknown`
    error: ErrorInfo | None  # the check's own, if it failed
    checked_at: Timestamp


class Step(ContractModel):
    id: StepId
    execution_id: ExecutionId
    parent_step_id: StepId | None
    ordinal: int
    depth: int
    name: str
    type: StepType
    status: StepStatus
    started_at: Timestamp
    ended_at: Timestamp | None
    duration_ms: int | None
    offset_ms: int
    input: Json
    output: Json
    error: ErrorInfo | None
    tool_name: str | None
    model: str | None
    tokens_input: int | None
    tokens_output: int | None
    attempt: int
    metadata: dict[str, Json]
    outcome: Outcome | None = None  # null: this call was not checked


class Trace(ContractModel):
    execution: ExecutionDetail
    steps: list[Step]
    anomalies: list[Anomaly]
    event_count: int
