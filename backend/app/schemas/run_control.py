"""Contract §14 (draft v1.3, not approved yet): run control."""

from typing import Self

from pydantic import Field, model_validator

from app.schemas.common import (
    ContractModel,
    ExecutionId,
    InterventionId,
    ParticipantId,
    Timestamp,
)
from app.schemas.enums import ControlState, InterventionAction, InterventionStatus, ShareRole


class ParticipantRef(ContractModel):
    id: ParticipantId
    display_name: str
    name_verified: bool  # always false: names are typed by the user, never checked
    role: ShareRole


class RunControl(ContractModel):
    execution_id: ExecutionId
    controllable: bool
    state: ControlState | None
    paused_ms: int
    paused_since: Timestamp | None
    sdk_last_poll_at: Timestamp | None
    controller: ParticipantRef | None
    last_intervention_ordinal: int


class InterventionCreate(ContractModel):
    action: InterventionAction
    text: str | None = Field(default=None, max_length=2000)
    client_request_id: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _text_belongs_to_instruct(self) -> Self:
        if self.action == "instruct" and not (self.text and self.text.strip()):
            raise ValueError("text is required for instruct")
        if self.action != "instruct" and self.text is not None:
            raise ValueError(f"text must be null for {self.action}")
        return self


class Intervention(ContractModel):
    id: InterventionId
    execution_id: ExecutionId
    ordinal: int
    action: InterventionAction
    text: str | None
    actor: ParticipantRef
    created_at: Timestamp
    control_state_before: ControlState
    control_state_after: ControlState
    status: InterventionStatus
    delivered_at: Timestamp | None
    confirmed_at: Timestamp | None
    confirmed_by_seq: int | None
    read_at: Timestamp | None
    read_by_seq: int | None


class Command(ContractModel):
    intervention_id: InterventionId
    ordinal: int
    action: InterventionAction
    text: str | None
    created_at: Timestamp


class CommandBatch(ContractModel):
    execution_id: ExecutionId
    control_state: ControlState
    commands: list[Command]
