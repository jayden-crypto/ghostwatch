"""Which schema each file in contract/fixtures/ must validate against.

Fixtures are named `<resource>.<operation>[.<variant>].json`. The (resource, operation) pair picks
the schema; the variant is free text. A fixture that matches nothing here fails the conformance
suite on purpose: either add its operation below or rename the fixture.

The pairs are the names the fixtures in contract/fixtures/ use (X1, PR #35): one name per endpoint.
Requesting a replay is `replays.create`, the raw event log is `executions.events`, and the ingest
response is `executions.ingest`.
"""

from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter

from app.schemas.agents import Agent
from app.schemas.anomalies import Anomaly
from app.schemas.common import ContractModel, ErrorEnvelope, Page
from app.schemas.events import IngestResponse, StoredEvent
from app.schemas.executions import ExecutionDetail, ExecutionSummary
from app.schemas.health import Health
from app.schemas.investigations import Investigation
from app.schemas.replays import Replay, ReplayClaim
from app.schemas.run_control import (
    CommandBatch,
    ControlChange,
    Intervention,
    Presence,
    RunControl,
    ShareLink,
    ShareLinkCreated,
    ShareSession,
    StreamHint,
)
from app.schemas.stats import StatsOverview, StatsTimeseries
from app.schemas.traces import Trace


class _Nothing(ContractModel):
    pass


class _HintFrame(ContractModel):
    after_ms: int
    event: Literal["hello", "changed", "ping", "end"]
    data: StreamHint


class _RevokedFrame(ContractModel):
    after_ms: int
    event: Literal["revoked"]
    data: _Nothing


# How a fixture writes down a stream: its frames, and when each arrives after the stream opened.
StreamFrame = Annotated[_HintFrame | _RevokedFrame, Field(discriminator="event")]

SCHEMAS: dict[tuple[str, str], Any] = {
    ("agents", "list"): Page[Agent],
    ("agents", "get"): Agent,
    ("agents", "create"): Agent,
    ("executions", "list"): Page[ExecutionSummary],
    ("executions", "get"): ExecutionDetail,
    ("executions", "create"): ExecutionDetail,
    ("executions", "trace"): Trace,
    ("executions", "events"): Page[StoredEvent],
    ("executions", "ingest"): IngestResponse,
    ("stats", "overview"): StatsOverview,
    ("stats", "timeseries"): StatsTimeseries,
    ("anomalies", "list"): Page[Anomaly],
    ("anomalies", "get"): Anomaly,
    ("anomalies", "update"): Anomaly,
    ("investigations", "list"): Page[Investigation],
    ("investigations", "get"): Investigation,
    ("investigations", "create"): Investigation,
    ("replays", "list"): Page[Replay],
    ("replays", "get"): Replay,
    ("replays", "create"): Replay,
    ("replays", "claim"): ReplayClaim,
    ("health", "get"): Health,
    ("share_links", "create"): ShareLinkCreated,
    ("share_links", "list"): Page[ShareLink],
    ("share_links", "revoke"): ShareLink,
    ("share", "join"): ShareSession,
    ("share", "session"): ShareSession,
    ("share", "trace"): Trace,
    ("share", "events"): Page[StoredEvent],
    ("share", "control"): RunControl,
    ("share", "control_changes"): Page[ControlChange],
    ("share", "heartbeat"): Presence,
    ("share", "interventions"): Page[Intervention],
    ("share", "hint"): StreamHint,
    ("share", "stream"): list[StreamFrame],
    ("control", "get"): RunControl,
    ("control", "changes"): Page[ControlChange],
    ("presence", "get"): Presence,
    ("interventions", "list"): Page[Intervention],
    ("interventions", "create"): Intervention,
    ("commands", "list"): CommandBatch,
}


def schema_for(filename: str) -> TypeAdapter[Any] | None:
    """The validator for a fixture file name, or None when nothing is mapped to it."""
    parts = filename.removesuffix(".json").split(".")
    if parts[0] == "error":
        return TypeAdapter(ErrorEnvelope)
    if len(parts) < 2 or (parts[0], parts[1]) not in SCHEMAS:
        return None
    return TypeAdapter(SCHEMAS[(parts[0], parts[1])])
