"""Contract §0 and §2: conventions and types shared by every schema."""

import math
import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    PlainSerializer,
    PlainValidator,
    StringConstraints,
    WithJsonSchema,
    model_validator,
)

from app.schemas.enums import EvidenceKind
from app.timeutil import format_timestamp

MAX_INTEGER = 2**31 - 1  # the largest that an integer column holds, such as `seq`
MAX_EXACT_INTEGER = 2**53 - 1  # the largest that JavaScript reads exactly; a bigint column holds more
_LOST_CHARACTER = re.compile("[\x00\ud800-\udfff]")
_CONTRACT_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")


class ContractModel(BaseModel):
    """Rejects unknown keys, so a payload that drifts from the contract fails validation.

    Response fields are declared without defaults: a nullable field must still be present.
    """

    model_config = ConfigDict(extra="forbid")


MAX_NESTING = 100


def storable(value: Any, level: int = 0) -> Any:
    """A request body with what the database can't store replaced.

    Postgres stores neither a NUL character nor half of a surrogate pair, and an agent that reads a binary
    file has both. Refusing such a body would cost the run everything else in it. The same goes for a value
    that is nested deeper than we can write out again. Infinity and NaN, which Python reads although JSON
    has neither, become text, as in the SDK.
    """
    if isinstance(value, str):
        return value if value.isascii() and "\x00" not in value else _LOST_CHARACTER.sub("\ufffd", value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if not isinstance(value, dict | list):
        return value
    if level >= MAX_NESTING:
        return "[cut off: nested too deeply]"
    if isinstance(value, list):
        return [storable(item, level + 1) for item in value]
    return {storable(key): storable(item, level + 1) for key, item in value.items()}


def _is_storable(value: str) -> str:
    if storable(value) != value:
        raise ValueError("must not contain a NUL character or half of a surrogate pair")
    return value


Typed = Annotated[str, AfterValidator(_is_storable)]  # typed in by a person, who can be told to change it


class IngestedModel(ContractModel):
    """The body of a request with which an agent reports something."""

    @model_validator(mode="before")
    @classmethod
    def _make_storable(cls, data: Any) -> Any:
        return storable(data)


def _prefixed_id(prefix: str) -> Any:
    return Annotated[str, StringConstraints(pattern=rf"^{prefix}_[0-9a-f]{{32}}$")]


AgentId = _prefixed_id("agt")
ExecutionId = _prefixed_id("exe")
StepId = _prefixed_id("stp")
EventId = _prefixed_id("evt")
AnomalyId = _prefixed_id("anm")
InvestigationId = _prefixed_id("inv")
ReplayId = _prefixed_id("rpl")
ShareLinkId = _prefixed_id("shr")
ParticipantId = _prefixed_id("ptc")
InterventionId = _prefixed_id("ivn")
AnyId = Annotated[str, StringConstraints(pattern=r"^(agt|exe|stp|evt|anm|inv|rpl|ivn)_[0-9a-f]{32}$")]

# Arbitrary JSON. Values come from parsed request bodies or JSONB columns, so they are JSON already.
Json = Any


def _contract_timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("timestamp must be timezone-aware")
        return value.astimezone(UTC)
    if isinstance(value, str):
        if not _CONTRACT_TIMESTAMP.fullmatch(value):
            raise ValueError("timestamp must be ISO 8601 UTC with millisecond precision and a Z suffix")
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    raise ValueError("timestamp must be an ISO 8601 string")


# Timestamp in a response: always serialised as 2026-11-14T10:32:05.123Z, and only that form validates.
Timestamp = Annotated[
    datetime,
    PlainValidator(_contract_timestamp),
    PlainSerializer(format_timestamp, return_type=str),
    WithJsonSchema({"type": "string", "format": "date-time", "examples": ["2026-11-14T10:32:05.123Z"]}),
]


def _require_string(value: Any) -> Any:
    """Requests must send ISO 8601 text (never epoch numbers); internal callers may pass a datetime."""
    if not isinstance(value, str | datetime):
        raise ValueError("timestamp must be an ISO 8601 string, not a number")
    return value


def _to_utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError:
        raise ValueError("timestamp is before the year 1 or after the year 9999 in UTC") from None


# Timestamp in a request: any ISO 8601 string with a UTC offset; converted to UTC.
InputTimestamp = Annotated[AwareDatetime, BeforeValidator(_require_string), AfterValidator(_to_utc)]


class Page[T](ContractModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class ErrorInfo(ContractModel):
    type: str
    message: str
    stacktrace: str | None


class Evidence(ContractModel):
    kind: EvidenceKind
    label: str
    ref_id: AnyId | None
    field: str | None
    observed: Json
    expected: Json
    excerpt: str | None


ErrorCode = Literal[
    "bad_request",
    "unauthorized",
    "forbidden",
    "not_found",
    "conflict",
    "execution_already_terminal",
    "not_in_control",
    "run_not_controllable",
    "invalid_control_transition",
    "validation_error",
    "side_effect_authorization_required",
    "internal_error",
    "llm_unavailable",
    "rate_limited",
    "database_unavailable",
]


class ErrorBody(ContractModel):
    code: ErrorCode
    message: str
    details: Json


class ErrorEnvelope(ContractModel):
    """Every non-2xx response."""

    error: ErrorBody
