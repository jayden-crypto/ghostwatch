"""The share API (contract §13): everything a person outside this machine can reach.

Only the share gateway serves these routes. Each one except `join` needs the participant's cookie, and
none takes an execution id. Credentials are checked before anything else about a request is looked at.
"""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool

from app import models
from app.api.deps import MAX_INTEGER, PageDep, SessionDep, SessionFactoryDep
from app.errors import ApiError
from app.schemas.common import Page
from app.schemas.events import StoredEvent
from app.schemas.run_control import (
    ControlChange,
    ControlHandOff,
    Intervention,
    InterventionCreate,
    JoinRequest,
    Presence,
    RunControl,
    ShareSession,
    StreamHint,
)
from app.schemas.traces import Trace
from app.services import control, handover, live, presence, share, traces
from app.timeutil import utcnow

COOKIE = "gw_participant"
COOKIE_PATH = "/api/v1/share"
MAX_BODY_BYTES = 64 * 1024  # far more than any request here needs

router = APIRouter(prefix="/share")


def _link(request: Request, session: SessionDep) -> models.ShareLink:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    link = share.link_for_token(session, token if scheme.lower() == "bearer" else None)
    session.commit()  # gives the database connection back: the body is read next, and may take any time to come
    return link


def _seat(request: Request, session: SessionDep) -> share.Seat:
    return share.seat_for_cookie(session, request.cookies.get(COOKIE))


LinkDep = Annotated[models.ShareLink, Depends(_link)]
SeatDep = Annotated[share.Seat, Depends(_seat)]


def _present_seat(session: SessionDep, seat: SeatDep) -> share.Seat:
    """For every POST: sending one shows that this person is here, also when it is then refused."""
    presence.sign_of_life(session, seat.participant)
    return seat


PresentSeatDep = Annotated[share.Seat, Depends(_present_seat)]


def _json_body(model: type[BaseModel], after: Callable[..., Any]) -> Any:
    """Read and validate a JSON body, but only once `after`, the credential check, has passed.

    FastAPI reads a declared body before it runs any dependency. Here that would let anybody on the
    internet send a body of any size and be told what is wrong with it.
    """

    async def read(request: Request, _: Annotated[Any, Depends(after)]) -> BaseModel:
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/json":
            raise ApiError(400, "bad_request", "The body must be sent as application/json.")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY_BYTES:
                raise ApiError(400, "bad_request", f"The body is larger than {MAX_BODY_BYTES} bytes.")
        try:
            return model.model_validate_json(bytes(body))
        except ValidationError as exc:
            errors = [{**error, "loc": ("body", *error["loc"])} for error in exc.errors()]
            raise RequestValidationError(errors) from exc

    return Depends(read)


@router.post("/join", response_model=ShareSession)
def join(
    request: Request,
    response: Response,
    session: SessionDep,
    link: LinkDep,
    body: Annotated[JoinRequest, _json_body(JoinRequest, _link)],
) -> ShareSession:
    seat, secret = share.join(session, link, request.cookies.get(COOKIE), body.display_name)
    response.set_cookie(
        COOKIE,
        secret,
        max_age=max(int((seat.link.expires_at - utcnow()).total_seconds()), 0),
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
        # uvicorn takes the scheme from X-Forwarded-Proto when the forwarder is on this machine.
        secure=request.url.scheme == "https",
    )
    return share.build_session(session, seat)


@router.get("/session", response_model=ShareSession)
def get_session(session: SessionDep, seat: SeatDep) -> ShareSession:
    return share.build_session(session, seat)


@router.get("/trace", response_model=Trace)
def get_trace(session: SessionDep, seat: SeatDep) -> Trace:
    return traces.get_trace(session, seat.link.execution_id)


@router.get("/events", response_model=Page[StoredEvent])
def list_events(
    session: SessionDep,
    seat: SeatDep,
    page: PageDep,
    after_seq: Annotated[int | None, Query(ge=0, le=MAX_INTEGER)] = None,
) -> Page[StoredEvent]:
    return traces.list_events(
        session, seat.link.execution_id, limit=page.limit, offset=page.offset, after_seq=after_seq
    )


@router.get("/control", response_model=RunControl)
def get_control(session: SessionDep, seat: SeatDep) -> RunControl:
    return control.get_control(session, seat.link.execution_id)


@router.get("/control/changes", response_model=Page[ControlChange])
def list_control_changes(session: SessionDep, seat: SeatDep, page: PageDep) -> Page[ControlChange]:
    return handover.list_changes(session, seat.link.execution_id, limit=page.limit, offset=page.offset)


@router.post("/control/request", response_model=RunControl)
def request_control(session: SessionDep, seat: PresentSeatDep) -> RunControl:
    return handover.request_control(session, seat.participant)


@router.post("/control/hand-off", response_model=RunControl)
def hand_off(
    session: SessionDep,
    seat: PresentSeatDep,
    body: Annotated[ControlHandOff, _json_body(ControlHandOff, _present_seat)],
) -> RunControl:
    return handover.hand_off(session, seat.participant, body.participant_id)


@router.post("/control/release", response_model=RunControl)
def release_control(session: SessionDep, seat: PresentSeatDep) -> RunControl:
    return handover.release(session, seat.participant)


@router.post("/heartbeat", response_model=Presence)
def heartbeat(session: SessionDep, seat: PresentSeatDep) -> Presence:
    # As of the heartbeat itself, so that the controller's own one shows a full lease.
    return presence.get_presence(session, seat.link.execution_id, now=seat.participant.last_seen_at)


@router.get("/interventions", response_model=Page[Intervention])
def list_interventions(session: SessionDep, seat: SeatDep, page: PageDep) -> Page[Intervention]:
    return control.list_interventions(session, seat.link.execution_id, limit=page.limit, offset=page.offset)


@router.post("/interventions", response_model=Intervention, status_code=201)
def create_intervention(
    response: Response,
    session: SessionDep,
    seat: PresentSeatDep,
    body: Annotated[InterventionCreate, _json_body(InterventionCreate, _present_seat)],
) -> Intervention:
    intervention, created = control.create_intervention(session, seat.participant, body)
    if not created:
        response.status_code = 200
    return intervention


@router.get("/hint", response_model=StreamHint)
def get_hint(session: SessionDep, seat: SeatDep) -> StreamHint:
    return live.get_hint(session, seat.link.execution_id)


@router.get("/stream")
async def stream(request: Request, session_factory: SessionFactoryDep) -> StreamingResponse:
    """Not a SeatDep: a dependency's session stays open as long as the response, here for hours."""
    secret = request.cookies.get(COOKIE)

    def execution_id() -> str:
        with session_factory() as session:
            return share.seat_for_cookie(session, secret).link.execution_id

    def look() -> StreamHint | None:
        with session_factory() as session:
            try:
                seat = share.seat_for_cookie(session, secret)
            except ApiError:
                return None
            return live.get_hint(session, seat.link.execution_id)

    run = await run_in_threadpool(execution_id)  # 401 before anything else happens
    return StreamingResponse(
        live.stream(request.app.state.changes, run, look),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
