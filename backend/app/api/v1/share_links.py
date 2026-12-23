from fastapi import APIRouter

from app.api.deps import PageDep, SessionDep, SettingsDep
from app.api.responses import errors
from app.schemas.common import Page
from app.schemas.run_control import ShareLink, ShareLinkCreate, ShareLinkCreated
from app.services import share as service

router = APIRouter(prefix="/executions/{execution_id}/share-links", tags=["control"])


@router.post(
    "",
    response_model=ShareLinkCreated,
    status_code=201,
    responses=errors(
        404,
        (
            409,
            "`controller_link_exists`, `run_not_controllable` or `execution_already_terminal`, all for a "
            "controller link only.",
        ),
        422,
    ),
    summary="Make a link that lets someone join this run",
)
def create_share_link(
    execution_id: str, body: ShareLinkCreate, session: SessionDep, settings: SettingsDep
) -> ShareLinkCreated:
    """The `token` is in this response only; Ghostwatch stores a hash of it.

    A viewer link can be used by any number of people. A controller link gives the right to pause, resume
    and instruct to the first person who opens it, and a run has at most one at a time. Links last 24
    hours unless `expires_in_ms` says otherwise (at most 7 days).
    """
    return service.create_link(session, execution_id, body, settings.share_public_origin)


@router.get(
    "", response_model=Page[ShareLink], responses=errors(404, 422), summary="List a run's share links"
)
def list_share_links(execution_id: str, session: SessionDep, page: PageDep) -> Page[ShareLink]:
    """Newest first, including expired and revoked ones. Tokens are never shown again."""
    return service.list_links(session, execution_id, limit=page.limit, offset=page.offset)


@router.delete("/{link_id}", response_model=ShareLink, responses=errors(404), summary="Revoke a share link")
def revoke_share_link(execution_id: str, link_id: str, session: SessionDep) -> ShareLink:
    """Everyone who joined through it loses access with their next request. Revoking again changes nothing."""
    return service.revoke_link(session, execution_id, link_id)
