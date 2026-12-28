from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import MAX_INTEGER, PageDep, SessionDep, require_api_key
from app.api.responses import errors
from app.schemas.common import Page
from app.schemas.run_control import CommandBatch, ControlChange, Intervention, Presence, RunControl
from app.services import control as service
from app.services import handover, presence

router = APIRouter(prefix="/executions/{execution_id}", tags=["control"])


@router.get("/control", response_model=RunControl, responses=errors(404), summary="Get a run's control state")
def get_control(execution_id: str, session: SessionDep) -> RunControl:
    """Whether the run can be controlled, whether it is paused and who controls it.

    A run started without `controllable: true` has `controllable: false` and a null `state`. A state
    that ends in `_requested` is what a person asked for; `running`, `paused` and `pause_expired` are
    what the agent itself reported.
    """
    return service.get_control(session, execution_id)


@router.get(
    "/control/changes",
    response_model=Page[ControlChange],
    responses=errors(404, 422),
    summary="List who got control of a run",
)
def list_control_changes(execution_id: str, session: SessionDep, page: PageDep) -> Page[ControlChange]:
    """Every time somebody got control of the run or gave it up, in order. Empty for an ordinary run."""
    return handover.list_changes(session, execution_id, limit=page.limit, offset=page.offset)


@router.get("/presence", response_model=Presence, responses=errors(404), summary="Who is on a run right now")
def get_presence(execution_id: str, session: SessionDep) -> Presence:
    """Everybody who joined through a share link and was heard from in the last 30 seconds.

    `lease_remaining_ms` counts down from the controller's last sign of life. It is null if nobody has
    control or the run has ended. Calling this doesn't make anybody present.
    """
    return presence.get_presence(session, execution_id)


@router.get(
    "/interventions",
    response_model=Page[Intervention],
    responses=errors(404, 422),
    summary="List what people asked of a run (the audit trail)",
)
def list_interventions(execution_id: str, session: SessionDep, page: PageDep) -> Page[Intervention]:
    """Every pause, resume and instruction, in order: who asked, when, and what became of it.

    `delivered_at` is when the SDK fetched it. `confirmed_at` and `confirmed_by_seq` point at the
    event in which the agent reported acting on it; without that event it is not shown as done.
    """
    return service.list_interventions(session, execution_id, limit=page.limit, offset=page.offset)


@router.get(
    "/commands",
    response_model=CommandBatch,
    responses=errors(
        401, 404, (409, "`run_not_controllable`: the run was not started with `controllable: true`."), 422
    ),
    dependencies=[Depends(require_api_key)],
    summary="Fetch new commands for a run (SDK poll)",
)
def poll_commands(
    execution_id: str,
    session: SessionDep,
    after_ordinal: Annotated[
        int, Query(ge=0, le=MAX_INTEGER, description="The highest ordinal already received")
    ] = 0,
) -> CommandBatch:
    """The SDK of a controllable run calls this about once a second.

    Returned commands are marked as delivered. Asking again with the same `after_ordinal` returns them
    again, so a lost response loses no command. While the agent is held, each call counts as a sign of life.
    """
    return service.poll_commands(session, execution_id, after_ordinal)
