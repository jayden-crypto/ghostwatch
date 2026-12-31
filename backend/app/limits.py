"""How much one person, and everybody without a valid link, may ask of the share gateway.

The gateway is the only part that strangers can reach. The counts are kept in this process, which is enough
because the gateway is one process. Who has no valid link or cookie shares one allowance with all others like
that, so guessing and flooding can't keep the people who have joined from their run.
"""

import hashlib
import math
import time
from collections import Counter
from dataclasses import dataclass, field

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.share import COOKIE
from app.errors import error_response

PER_PERSON = (600, 20.0)  # so many requests at once, and so many more per second
PER_PERSON_STEERING = (30, 1.0)  # pause, resume and instruct
STRANGERS = (500, 20.0)  # requests with a secret that hasn't been accepted before, all together
STREAMS_PER_PERSON = 10  # open pages
STREAMS = 500
MAX_REMEMBERED = 10_000


@dataclass
class Allowance:
    size: float
    per_second: float
    left: float = field(init=False)
    at: float = field(init=False)

    def __post_init__(self) -> None:
        self.left, self.at = self.size, time.monotonic()

    def take(self) -> float | None:
        """None if there was something left, or the seconds until there is."""
        now = time.monotonic()
        self.left = min(self.size, self.left + (now - self.at) * self.per_second)
        self.at = now
        if self.left < 1:
            return (1 - self.left) / self.per_second
        self.left -= 1
        return None


class GatewayLimitsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.strangers = Allowance(*STRANGERS)
        self.known: dict[str, tuple[Allowance, Allowance]] = {}  # by secret, the longest unused first
        self.streams: Counter[str] = Counter()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        secret = _secret(request)
        wait = self._wait(
            secret, steers=request.method == "POST" and scope["path"].endswith("/interventions")
        )
        is_stream = scope["path"].endswith("/share/stream")
        if wait is None and is_stream and self._too_many_streams(secret):
            wait = 30.0
        if wait is not None:
            response = error_response(429, "rate_limited", "Too many requests. Try again in a moment.")
            response.headers["Retry-After"] = str(math.ceil(wait))
            await response(scope, receive, send)
            return

        async def send_and_remember(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] < 400:
                self._remember(secret)
            await send(message)

        if is_stream:
            self.streams[secret] += 1
        try:
            await self.app(scope, receive, send_and_remember)
        finally:
            if is_stream:
                self.streams[secret] -= 1
                self.streams += Counter()  # drops the zeros

    def _wait(self, secret: str, *, steers: bool) -> float | None:
        allowances = self.known.pop(secret, None)
        if allowances is None:
            return self.strangers.take()
        self.known[secret] = allowances  # last again
        requests, steering = allowances
        return requests.take() or (steering.take() if steers else None)

    def _too_many_streams(self, secret: str) -> bool:
        return self.streams[secret] >= STREAMS_PER_PERSON or self.streams.total() >= STREAMS

    def _remember(self, secret: str) -> None:
        if secret in self.known:
            return
        self.known[secret] = Allowance(*PER_PERSON), Allowance(*PER_PERSON_STEERING)
        if len(self.known) > MAX_REMEMBERED:
            del self.known[next(iter(self.known))]


def _secret(request: Request) -> str:
    """What the endpoint will check: the link's token to join, and the participant's cookie for the rest."""
    if request.url.path.endswith("/share/join"):
        value = request.headers.get("authorization", "").partition(" ")[2]
    else:
        value = request.cookies.get(COOKIE, "")
    return hashlib.sha256(value.encode()).hexdigest()
