"""The share gateway: a separate process that serves the share API and nothing else.

    uv run uvicorn app.share_gateway:app --port 8002 --timeout-graceful-shutdown 3

A tunnel ends on this machine, so its requests look local and "came through the tunnel" cannot be
checked. What people outside must not reach is therefore not served by this process at all: no
dashboard endpoint, no ingestion, no docs. Open streams never end by themselves, hence the
shutdown timeout.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.share import router
from app.errors import UnhandledErrorMiddleware, register_error_handlers
from app.limits import GatewayLimitsMiddleware
from app.services.live import ChangeFeed


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.changes = ChangeFeed()
    try:
        yield
    finally:
        await app.state.changes.close()


def create_share_app() -> FastAPI:
    app = FastAPI(
        title="Ghostwatch share gateway",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,  # a redirect is an answer too, and it repeats the Host header
        lifespan=lifespan,
    )
    app.add_middleware(GatewayLimitsMiddleware)
    app.add_middleware(UnhandledErrorMiddleware)
    register_error_handlers(app)
    app.include_router(router, prefix="/api/v1")
    return app


app = create_share_app()
