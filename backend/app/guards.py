"""Two checks on where a request to the main API comes from.

The API has no login and is meant for this machine, but every web page that is open in a browser here can send
requests to it. So a request under a foreign name is refused (a page can point its own domain at 127.0.0.1 and
would then be allowed to read the answers), and so is one from a foreign page that would change something.
"""

import ipaddress

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.errors import error_response

READS = {"GET", "HEAD", "OPTIONS"}


class OriginGuardMiddleware:
    def __init__(self, app: ASGIApp, *, hosts: list[str], origins: list[str]) -> None:
        self.app = app
        self.hosts = {host.lower() for host in hosts}
        self.origins = set(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        problem = self._problem(scope) if scope["type"] == "http" else None
        if problem is None:
            await self.app(scope, receive, send)
        else:
            await error_response(403, "forbidden", problem)(scope, receive, send)

    def _problem(self, scope: Scope) -> str | None:
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        if not self._is_ours(_name(host)):
            return "Ghostwatch does not answer under this host name. Add it to ALLOWED_HOSTS if it is yours."
        origin = headers.get("origin")
        own = f"{scope['scheme']}://{host}"  # the API's own /docs page
        if scope["method"] not in READS and origin not in (None, own) and origin not in self.origins:
            return "This page may not change anything in Ghostwatch. Add its origin to CORS_ORIGINS if it is yours."
        return None

    def _is_ours(self, name: str) -> bool:
        """An address can't be pointed anywhere else, unlike a name."""
        if name == "localhost" or name.endswith(".localhost") or name in self.hosts:
            return True
        try:
            ipaddress.ip_address(name)
        except ValueError:
            return False
        return True


def _name(host: str) -> str:
    """`localhost:8000` -> `localhost`, `[::1]:8000` -> `::1`."""
    if host.startswith("["):
        return host[1:].partition("]")[0]
    return host.partition(":")[0].lower()
