"""A stub Ghostwatch API on localhost, and a fixture that resets the SDK between tests."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.parse
import uuid
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

import ghostwatch as gw
from ghostwatch import client
from ghostwatch.client import NullTransport

API_KEY = "stub-key"


class StubApi:
    """Records every request. `fail_next(n, status)` makes the next n event posts fail."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, Any], str | None]] = []
        self.replays: dict[str, dict[str, Any]] = {}  # replay id -> {"claim", "agent_slug", "status"}
        self.commands: list[dict[str, Any]] = []  # what people have asked of the (single) controllable run
        self.polls = 0
        self.outage: int | None = None  # answer every request with this status instead
        self.hang_s = 0.0  # wait this long before answering a poll
        self.known_agents: set[str] | None = None  # if set, runs of any other agent get a 404
        self.lost_answers = 0  # so many runs are created without the SDK hearing of it
        self.keys: list[str | None] = []  # the Idempotency-Key of each POST /executions
        self.timed_out_at: int | None = None  # an older backend's timeout took this seq
        self._failures: list[int] = []
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}/api/v1"

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def add_replay(self, claim: dict[str, Any], agent_slug: str, status: str = "pending") -> None:
        """A replay request waiting for a worker, with the claim response it will be given."""
        self.replays[claim["replay"]["id"]] = {"claim": claim, "agent_slug": agent_slug, "status": status}

    def command(self, action: str, text: str | None = None) -> str:
        """Someone pauses, resumes or instructs the run. Returns the intervention id."""
        with self._lock:
            ordinal = len(self.commands) + 1
            intervention_id = f"ivn_{ordinal:032x}"
            self.commands.append(
                {
                    "intervention_id": intervention_id,
                    "ordinal": ordinal,
                    "action": action,
                    "text": text,
                    "created_at": "2026-12-23T10:00:00.000Z",
                }
            )
            return intervention_id

    def _read(self, path: str) -> tuple[int, dict[str, Any]]:
        if "/commands?" in path:
            time.sleep(self.hang_s)
        with self._lock:
            if self.outage is not None:
                return self.outage, stub_error(self.outage)
            if "/commands?after_ordinal=" in path:
                self.polls += 1
                after = int(path.rsplit("=", 1)[1])
                commands = [command for command in self.commands if command["ordinal"] > after]
                return 200, {
                    "execution_id": path.split("/")[2],
                    "control_state": "running",  # the SDK must not rely on this
                    "commands": commands,
                }
            if path.startswith("/replays?"):
                pending = [r["claim"]["replay"] for r in self.replays.values() if r["status"] == "pending"]
                query = dict(urllib.parse.parse_qsl(path.partition("?")[2]))
                limit, offset = int(query["limit"]), int(query.get("offset", 0))
                page = pending[offset : offset + limit]
                return 200, {"items": page, "total": len(pending), "limit": limit, "offset": offset}
            for replay in self.replays.values():
                original = replay["claim"]["bundle"]["original_execution"]
                if path == f"/executions/{original['id']}":
                    return 200, original
                if path == f"/agents/{original['agent_id']}":
                    return 200, {"id": original["agent_id"], "slug": replay["agent_slug"]}
            return 404, {"error": {"code": "not_found", "message": path, "details": None}}

    def fail_next(self, count: int, status: int) -> None:
        with self._lock:
            self._failures += [status] * count

    def posts(self, suffix: str) -> list[dict[str, Any]]:
        with self._lock:
            return [body for path, body, _ in self.requests if path.endswith(suffix)]

    def events(self) -> list[dict[str, Any]]:
        """Every event from every successful batch, in arrival order."""
        with self._lock:
            return [
                event
                for path, body, _ in self.requests
                if path.endswith("/events")
                for event in body["events"]
            ]

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self._send(*api._read(self.path.removeprefix("/api/v1")))

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw) if raw else {}
                path = self.path.removeprefix("/api/v1")
                if path == "/executions":
                    api.keys.append(self.headers.get("Idempotency-Key"))
                    if api.lost_answers:
                        api.lost_answers -= 1
                        self.close_connection = True
                        return
                self._send(*api._respond(path, body, self.headers.get("Authorization")))

            def _send(self, status: int, response: dict[str, Any]) -> None:
                payload = json.dumps(response).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: Any) -> None:
                pass

        return Handler

    def _respond(
        self, path: str, body: dict[str, Any], authorization: str | None
    ) -> tuple[int, dict[str, Any]]:
        with self._lock:
            if authorization != f"Bearer {API_KEY}":
                return 401, {
                    "error": {
                        "code": "unauthorized",
                        "message": "Missing or invalid API key.",
                        "details": None,
                    }
                }
            if self.outage is not None:
                return self.outage, stub_error(self.outage)
            if path.endswith("/events") and self._failures:
                status = self._failures.pop(0)
                return status, stub_error(status)
            if path.endswith("/events") and self.timed_out_at is not None:
                for event in body["events"]:
                    if event["seq"] == self.timed_out_at or event["type"] != "log":
                        return 409, {
                            "error": {
                                "code": "execution_already_terminal",
                                "message": "timed out",
                                "details": {"execution_status": "timed_out", "rejected_seq": event["seq"]},
                            }
                        }
            self.requests.append((path, body, authorization))
            if path.startswith("/replays/") and path.endswith("/claim"):
                replay = self.replays.get(path.split("/")[2])
                if replay is None or replay["status"] != "pending":
                    return 409, {"error": {"code": "conflict", "message": "already claimed", "details": None}}
                replay["status"] = "claimed"
                return 200, replay["claim"]
            if path == "/agents":
                agent_id = "agt_" + "a" * 32
                if self.known_agents is not None:
                    agent_id = f"agt_{uuid.uuid4().hex}"
                    self.known_agents.add(agent_id)
                return 201, {"id": agent_id}
            if path == "/executions":
                if self.known_agents is not None and body["agent_id"] not in self.known_agents:
                    return 404, {"error": {"code": "not_found", "message": "no such agent", "details": None}}
                return 201, {"id": f"exe_{uuid.uuid4().hex}"}
            return 202, {"accepted": len(body["events"]), "duplicates": 0, "execution_status": "running"}


def stub_error(status: int) -> dict[str, Any]:
    return {"error": {"code": "stub", "message": f"stub failure {status}", "details": None}}


def wait_for(predicate: Callable[[], bool], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def wait_until_open(run: gw.Execution) -> None:
    """The run is in Ghostwatch and the sender is idle: from here on, a test's `flush()` sends the events."""
    assert wait_for(lambda: run.id is not None)
    with gw._sdk.transport._drain_lock:
        pass


def closed_port_url() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}/api/v1"


AGENT = gw.Agent(slug="research-assistant", name="Research Assistant", framework="custom")


@pytest.fixture
def api() -> Iterator[StubApi]:
    stub = StubApi()
    yield stub
    stub.stop()


@pytest.fixture
def quick_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """The background sender tries again after 0.01 s, then every 0.02 s. In reality: 0.5 s, then up to 5 s."""
    monkeypatch.setattr(client, "FIRST_RETRY_DELAY", 0.01)
    monkeypatch.setattr(client, "MAX_RETRY_DELAY", 0.02)


@pytest.fixture(autouse=True)
def reset_sdk() -> Iterator[None]:
    yield
    for sender in gw._sdk.senders():
        sender.flush(timeout=0.2)
        sender.start_over_in_child()  # forget what is left
        sender.close()
    gw._sdk.transport = NullTransport()
    gw._sdk.replaced.clear()
    gw._sdk.clock = None
    gw._sdk.initialised = False
    gw._sdk.last_execution = None
    gw._sdk._warned.clear()


@pytest.fixture
def sdk(api: StubApi) -> StubApi:
    """The SDK initialised against the stub, sending only on explicit flush."""
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=60, batch_size=10_000, timeout=10)
    return api
