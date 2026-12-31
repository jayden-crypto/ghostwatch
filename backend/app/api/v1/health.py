import logging

from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import __version__
from app.api.deps import SessionDep, SettingsDep
from app.api.responses import errors
from app.errors import ApiError
from app.schemas.health import Health

logger = logging.getLogger("ghostwatch")
router = APIRouter(tags=["health"])


@router.get(
    "/health",
    response_model=Health,
    responses=errors(503),
    summary="Backend, database and LLM provider status",
)
def get_health(session: SessionDep, settings: SettingsDep) -> Health:
    """200 if Ghostwatch can do its work, and 503 if it cannot reach its database.

    `database` is the result of a real query. The error's `details` has the same fields as the answer, with
    `database` set to `error`.
    `llm_configured` says whether the configured investigation provider can run: `rule_based`
    always can, `fable` only with an API key. `llm_model` is null for `rule_based`.
    """
    try:
        session.execute(text("SELECT 1"))
        database = "ok"
    except SQLAlchemyError as exc:
        logger.warning("Health check could not reach the database: %s", type(exc).__name__)
        database = "error"
    health = Health(
        status="ok",
        version=__version__,
        database=database,
        llm_provider=settings.llm_provider,
        llm_configured=settings.llm_configured,
        llm_model=settings.llm_model_in_use,
    )
    if database == "error":
        message = "The API is up, but it cannot reach its database."
        raise ApiError(503, "database_unavailable", message, health.model_dump(mode="json"))
    return health
