"""Contract §5: event ingestion."""

from typing import Annotated, Literal

from pydantic import Field

from app.schemas.common import (
    MAX_EXACT_INTEGER,
    MAX_INTEGER,
    ContractModel,
    EventId,
    IngestedModel,
    InterventionId,
    Json,
    StepId,
    Timestamp,
)
from app.schemas.common import InputTimestamp as EventTime
from app.schemas.enums import EventType, ExecutionStatus, PauseExpiryReason, StepType


class ErrorInfoInput(ContractModel):
    type: str
    message: str
    stacktrace: str | None = None


class StepStartedPayload(ContractModel):
    step_id: StepId
    parent_step_id: StepId | None = None
    name: str = Field(min_length=1)
    step_type: StepType
    input: Json = None
    tool_name: str | None = None
    model: str | None = None
    attempt: int = Field(default=1, ge=1, lt=MAX_INTEGER)
    metadata: dict[str, Json] = Field(default_factory=dict)


class StepCompletedPayload(ContractModel):
    step_id: StepId
    output: Json = None
    tokens_input: int | None = Field(default=None, ge=0, lt=MAX_INTEGER)
    tokens_output: int | None = Field(default=None, ge=0, lt=MAX_INTEGER)
    metadata: dict[str, Json] = Field(default_factory=dict)


class StepFailedPayload(ContractModel):
    step_id: StepId
    error: ErrorInfoInput
    output: Json = None


class ExecutionCompletedPayload(ContractModel):
    output: Json = None


class ExecutionFailedPayload(ContractModel):
    error: ErrorInfoInput


class ExecutionTimedOutPayload(ContractModel):
    pass


class LogPayload(ContractModel):
    level: Literal["debug", "info", "warning", "error"]
    message: str
    step_id: StepId | None = None


class Checkpoint(ContractModel):
    step_type: StepType
    name: str


class ControlPausedPayload(ContractModel):
    intervention_id: InterventionId
    before: Checkpoint


class ControlResumedPayload(ContractModel):
    intervention_id: InterventionId
    paused_ms: int = Field(ge=0, lt=MAX_EXACT_INTEGER)


class ControlPauseExpiredPayload(ContractModel):
    intervention_id: InterventionId
    reason: PauseExpiryReason
    paused_ms: int = Field(ge=0, lt=MAX_EXACT_INTEGER)


class ControlInstructionReceivedPayload(ContractModel):
    intervention_id: InterventionId


class ControlInstructionReadPayload(ContractModel):
    intervention_ids: list[InterventionId] = Field(min_length=1)


class _Event(ContractModel):
    seq: int = Field(ge=1, lt=MAX_INTEGER)  # after a timeout it is stored one higher (late_events)
    timestamp: EventTime


class StepStarted(_Event):
    type: Literal["step.started"]
    payload: StepStartedPayload


class StepCompleted(_Event):
    type: Literal["step.completed"]
    payload: StepCompletedPayload


class StepFailed(_Event):
    type: Literal["step.failed"]
    payload: StepFailedPayload


class ExecutionCompleted(_Event):
    type: Literal["execution.completed"]
    payload: ExecutionCompletedPayload


class ExecutionFailed(_Event):
    type: Literal["execution.failed"]
    payload: ExecutionFailedPayload


class ExecutionTimedOut(_Event):
    type: Literal["execution.timed_out"]
    payload: ExecutionTimedOutPayload


class Log(_Event):
    type: Literal["log"]
    payload: LogPayload


class ControlPaused(_Event):
    type: Literal["control.paused"]
    payload: ControlPausedPayload


class ControlResumed(_Event):
    type: Literal["control.resumed"]
    payload: ControlResumedPayload


class ControlPauseExpired(_Event):
    type: Literal["control.pause_expired"]
    payload: ControlPauseExpiredPayload


class ControlInstructionReceived(_Event):
    type: Literal["control.instruction_received"]
    payload: ControlInstructionReceivedPayload


class ControlInstructionRead(_Event):
    type: Literal["control.instruction_read"]
    payload: ControlInstructionReadPayload


ControlEvent = (
    ControlPaused | ControlResumed | ControlPauseExpired | ControlInstructionReceived | ControlInstructionRead
)

IngestEvent = Annotated[
    StepStarted
    | StepCompleted
    | StepFailed
    | ExecutionCompleted
    | ExecutionFailed
    | ExecutionTimedOut
    | Log
    | ControlEvent,
    Field(discriminator="type"),
]


class IngestRequest(IngestedModel):
    events: list[IngestEvent] = Field(min_length=1, max_length=500)


class IngestResponse(ContractModel):
    accepted: int
    duplicates: int
    execution_status: ExecutionStatus


class StoredEvent(ContractModel):
    """One row of the raw evidence view (GET /executions/{id}/events)."""

    id: EventId
    seq: int
    type: EventType
    timestamp: Timestamp
    received_at: Timestamp
    payload: dict[str, Json]
