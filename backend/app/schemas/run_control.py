"""Contract §13 and §14: sharing a run and controlling it."""

import unicodedata
from typing import Annotated, Self

from pydantic import AfterValidator, Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from app.schemas.common import (
    ContractModel,
    ExecutionId,
    InterventionId,
    ParticipantId,
    ShareLinkId,
    Timestamp,
)
from app.schemas.enums import (
    ControlChangeReason,
    ControlState,
    ExecutionStatus,
    InterventionAction,
    InterventionStatus,
    ShareRole,
)
from app.schemas.events import Checkpoint

HOUR_MS = 3_600_000


def _storable(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain a NUL character")  # Postgres cannot store one
    return value


Typed = Annotated[str, AfterValidator(_storable)]  # typed in by a person, anywhere on the internet


_BREAKS_TEXT = {"Cc", "Zl", "Zp"}  # Unicode categories: control characters and line breaks
_TURNS_TEXT = {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}  # Unicode bidi classes


def _readable(what: str) -> AfterValidator:
    """For short texts that are shown next to others: they must not break those up or turn them around.

    Other invisible characters stay allowed: some emoji and names in some languages need them.
    """

    def check(value: str) -> str:
        for char in value:
            if unicodedata.category(char) in _BREAKS_TEXT or unicodedata.bidirectional(char) in _TURNS_TEXT:
                raise PydanticCustomError(
                    "unreadable_characters",
                    f"{what} can't contain line breaks, control characters or characters that change the text direction.",
                )
        return value

    return AfterValidator(check)


class ShareLinkCreate(ContractModel):
    role: ShareRole
    label: Annotated[str, _readable("A label")] | None = None
    expires_in_ms: int = Field(default=24 * HOUR_MS, ge=1, le=7 * 24 * HOUR_MS)


class JoinRequest(ContractModel):
    display_name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=40),
        _readable("A name"),
    ]


class ParticipantRef(ContractModel):
    id: ParticipantId
    display_name: str
    name_verified: bool  # always false: names are typed by the user, never checked
    role: ShareRole  # of the link they joined with; who has control is RunControl.controller


class ShareLink(ContractModel):
    id: ShareLinkId
    execution_id: ExecutionId
    role: ShareRole
    label: str | None
    created_at: Timestamp
    expires_at: Timestamp
    revoked_at: Timestamp | None
    claimed_by: ParticipantRef | None
    participant_count: int


class ShareLinkCreated(ContractModel):
    link: ShareLink
    token: str
    join_path: str
    join_url: str | None


class ShareSession(ContractModel):
    participant: ParticipantRef
    execution_id: ExecutionId
    agent_name: str
    link_expires_at: Timestamp


class StreamHint(ContractModel):
    execution_id: ExecutionId
    execution_status: ExecutionStatus
    last_seq: int
    last_intervention_ordinal: int
    control_revision: int
    control_state: ControlState | None


class ControlRequest(ContractModel):
    participant: ParticipantRef
    requested_at: Timestamp


class ControlChange(ContractModel):
    ordinal: int
    changed_at: Timestamp
    reason: ControlChangeReason
    controller: ParticipantRef | None  # null when they gave it up without naming anybody
    previous_controller: ParticipantRef | None


class ControlHandOff(ContractModel):
    participant_id: ParticipantId


class Presence(ContractModel):
    execution_id: ExecutionId
    people: list[ParticipantRef]
    lease_remaining_ms: int | None


class RunControl(ContractModel):
    execution_id: ExecutionId
    controllable: bool
    state: ControlState | None
    paused_ms: int
    paused_since: Timestamp | None
    held_before: Checkpoint | None
    sdk_last_poll_at: Timestamp | None
    controller: ParticipantRef | None
    control_requests: list[ControlRequest]
    last_intervention_ordinal: int


class InterventionCreate(ContractModel):
    action: InterventionAction
    text: Typed | None = Field(default=None, max_length=2000)
    client_request_id: Typed = Field(min_length=1, max_length=100)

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
