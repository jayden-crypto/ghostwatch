"""Background transport: batches events and sends them without ever blocking or failing the agent.

Every network call happens on a daemon thread (or inside an explicit, time-bounded `flush`). When
Ghostwatch is unreachable the events of a run are retried a few times and then dropped with a
warning. A run that has no events yet loses nothing by waiting, so it is retried until it has some. The events of a controllable run are retried for as long as the process lives, because they
are the evidence of what a paused run did during an outage. When Ghostwatch has timed a run out that is
still going, it stores what the run sends later. If it refuses that, as older versions do, only log lines
are sent from then on, and the rest is dropped with a warning. Nothing here raises into the host program.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from typing import Any

logger = logging.getLogger("ghostwatch")

MAX_EVENTS_PER_REQUEST = 500  # API limit per batch
MAX_PENDING_PER_RUN = 10_000
MAX_ATTEMPTS = 5  # to send a run's events in the background; then the run is given up on, unless controllable
FIRST_RETRY_DELAY = 0.5  # seconds; it doubles from one try to the next
MAX_RETRY_DELAY = 5.0
MAX_ANSWER_BYTES = 16 * 1024 * 1024  # far more than Ghostwatch ever answers the SDK


class _Rejected(Exception):
    """The server understood the request and refused it (4xx): retrying cannot help."""


class _NotFound(_Rejected):
    """Ghostwatch doesn't know an id in the request."""


class _AlreadyEnded(_Rejected):
    """The run has ended in Ghostwatch, which only takes log events from it now."""

    def __init__(self, message: str, rejected_seq: int | None) -> None:
        super().__init__(message)
        self.rejected_seq = rejected_seq


class _Unavailable(Exception):
    """Network failure, timeout or 5xx: worth retrying."""


class _RunState:
    def __init__(self, run: Any) -> None:
        self.run = run
        self.pending: deque[dict[str, Any]] = deque()
        self.closed = False  # the terminal event has been queued
        self.dead = False  # given up on: further events are dropped
        self.logs_only = False  # Ghostwatch ended the run before the agent did
        self.failures = 0  # in a row
        self.failed_sends = 0  # those of them with events waiting, without the ones during a flush
        self.next_attempt = 0.0
        self.create_now = False  # create the execution even if no event is waiting


class _Flush:
    """Somebody waits until `deadline` for everything to be sent."""

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline
        self.sent = False
        self.done = threading.Event()


class Transport:
    def __init__(
        self,
        api_url: str,
        api_key: str,
        agent: Any,
        *,
        flush_interval: float = 0.5,
        batch_size: int = 50,
        timeout: float = 5.0,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.agent = agent
        self.flush_interval = flush_interval
        self.batch_size = batch_size
        self.timeout = timeout
        try:
            tools = agent.allowed_tools
            rule = [None if tools is None else sorted(tools), agent.allowed_tools_mode]
            described = json.dumps([agent.to_payload(), rule])  # as it is now: the agent may change it later
        except Exception:
            described = object()  # like no other
        self.settings = (self.api_url, api_key, described, flush_interval, batch_size, timeout)
        self._agent_id: str | None = None
        self._states: list[_RunState] = []
        self._by_run: dict[int, _RunState] = {}
        self._buffer_lock = threading.Lock()
        self._drain_lock = threading.Lock()  # one sender at a time keeps events in order
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._flushes: list[_Flush] = []
        self._thread: threading.Thread | None = None
        self._urlopen = urllib.request.urlopen
        # A process's first lookup of an address loads a codec and sets up the system's resolver. An agent that
        # forked while the sender was at it left the child with half of that: on Linux it could never send
        # anything, on macOS it crashed. So get it over with, for an address that needs no network.
        with contextlib.suppress(OSError):
            socket.getaddrinfo("127.0.0.1", 0)

    def start_over_in_child(self) -> None:
        """This process is a fork. The parent sends what was waiting, and its sender may have held the locks."""
        self._states, self._by_run, self._flushes = [], {}, []
        self._buffer_lock, self._drain_lock = threading.Lock(), threading.Lock()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread = None
        self._urlopen = self._first_urlopen_in_child

    def _first_urlopen_in_child(self, request: urllib.request.Request, *, timeout: float) -> Any:
        """What `urlopen` does, without two things that a forked process may not survive.

        macOS crashes one that asks the system for its proxies, so this takes those in the environment. And if
        the parent was setting up TLS when it forked, doing so here can wait forever, so this does it only for
        an https address, and never in the fork itself.
        """
        opener = urllib.request.OpenerDirector()
        opener.add_handler(urllib.request.ProxyHandler(urllib.request.getproxies_environment()))
        for handler in (
            urllib.request.HTTPHandler,
            urllib.request.HTTPDefaultErrorHandler,
            urllib.request.HTTPRedirectHandler,
            urllib.request.HTTPErrorProcessor,
            urllib.request.UnknownHandler,
        ):
            opener.add_handler(handler())
        if self.api_url.startswith("https:"):
            opener.add_handler(urllib.request.HTTPSHandler())
        self._urlopen = opener.open
        return opener.open(request, timeout=timeout)

    # -- called from the agent's threads: must be quick and must not raise ---------------------

    def open(self, run: Any) -> None:
        """Create the run in Ghostwatch now, not with its first event: that one may never come."""
        with self._buffer_lock:
            self._state_of(run).create_now = True
        self._ensure_thread()
        self._wake.set()

    def enqueue(self, run: Any, event: dict[str, Any], *, terminal: bool = False) -> None:
        with self._buffer_lock:
            state = self._state_of(run)
            if state.dead or (state.logs_only and event["type"] != "log"):
                # Keep the state until the run ends, so its later events are still recognised and dropped.
                state.closed = state.closed or terminal
                return
            if len(state.pending) >= MAX_PENDING_PER_RUN:
                self._give_up(state, f"more than {MAX_PENDING_PER_RUN} events are waiting to be sent")
                return
            state.pending.append(event)
            state.closed = state.closed or terminal
            should_wake = terminal or len(state.pending) >= self.batch_size
        self._ensure_thread()
        if should_wake:
            self._wake.set()

    def _state_of(self, run: Any) -> _RunState:
        """Caller holds the buffer lock."""
        state = self._by_run.get(id(run))
        if state is None:
            state = _RunState(run)
            self._by_run[id(run)] = state
            self._states.append(state)
        return state

    def flush(self, timeout: float = 5.0) -> bool:
        """Send everything that is waiting, trying again while Ghostwatch is unreachable and `timeout` allows.

        Returns True if nothing is waiting any more: it was sent, or dropped with a warning. An agent often ends
        right after this, so there may be no later try.

        The background thread does the sending. Not every step of a request can be given a time limit (looking up
        the server's name can't, nor can an answer that comes in small pieces), but waiting for the thread can.
        """
        with self._buffer_lock:
            if not self._states:
                return True
            request = _Flush(time.monotonic() + timeout)
            self._flushes.append(request)
        self._ensure_thread()
        self._wake.set()
        return request.done.wait(timeout) and request.sent

    def _flush(self, deadline: float) -> bool:
        with self._drain_lock:
            delay = FIRST_RETRY_DELAY
            while True:
                self._drain(force=True, deadline=deadline)
                with self._buffer_lock:
                    unreachable = any(state.pending and state.failures for state in self._states)
                if not unreachable or time.monotonic() + delay >= deadline:
                    return self.pending_count() == 0
                time.sleep(delay)
                delay = min(delay * 2, MAX_RETRY_DELAY)

    def pending_count(self) -> int:
        with self._buffer_lock:
            return sum(len(state.pending) for state in self._states)

    def close(self) -> None:
        """Another sender takes the runs that start from now on. This one stops when the last of its own is sent."""
        self._stop.set()
        self._wake.set()

    # -- background thread ---------------------------------------------------------------------

    def _ensure_thread(self) -> None:
        thread = self._thread
        if thread is None or not thread.is_alive():
            with self._buffer_lock:
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._loop, name="ghostwatch-flush", daemon=True)
                    self._thread.start()

    def _loop(self) -> None:
        while True:
            with self._buffer_lock:
                if self._stop.is_set() and not self._states and not self._flushes:
                    self._thread = None  # a run that still starts here starts a new one
                    return
            self._wake.wait(self.flush_interval)
            self._wake.clear()
            try:
                with self._buffer_lock:
                    flushes, self._flushes = self._flushes, []
                for flush in flushes:
                    try:
                        flush.sent = self._flush(flush.deadline)
                    finally:
                        flush.done.set()
                if flushes:
                    continue  # that was a try already: another one would count against the run
                with self._drain_lock:
                    self._drain(force=False, deadline=None)
            except Exception:  # the sender must survive anything
                logger.warning("Ghostwatch: unexpected error while sending events", exc_info=True)

    def _drain(self, *, force: bool, deadline: float | None) -> None:
        with self._buffer_lock:
            states = list(self._states)
        for state in states:
            if deadline is not None and time.monotonic() >= deadline:
                break
            waiting = state.pending or (state.create_now and state.run.id is None)
            if waiting and not state.dead and (force or time.monotonic() >= state.next_attempt):
                self._send_run(state, deadline)
        with self._buffer_lock:
            finished = [state for state in self._states if state.closed and not state.pending]
            for state in finished:
                self._states.remove(state)
                del self._by_run[id(state.run)]

    def _send_run(self, state: _RunState, deadline: float | None) -> None:
        try:
            if state.run.id is None:
                state.run.id = self._create_execution(state.run, deadline)
            while True:
                with self._buffer_lock:
                    batch = list(state.pending)[:MAX_EVENTS_PER_REQUEST]
                if not batch:
                    break
                try:
                    self._post(f"/executions/{state.run.id}/events", {"events": batch}, deadline)
                except _AlreadyEnded as exc:
                    self._keep_only_logs(state, exc)
                    continue
                with self._buffer_lock:
                    for _ in batch:
                        state.pending.popleft()
                state.failed_sends = 0  # some got through, so it is worth trying the rest
            state.failures = state.failed_sends = 0
        except _Rejected as exc:
            with self._buffer_lock:
                self._give_up(state, str(exc))
        except _Unavailable as exc:
            state.failures += 1
            if state.pending and deadline is None:  # a flush ends by itself, so its tries don't count
                state.failed_sends += 1
            if state.failed_sends >= MAX_ATTEMPTS and not state.run.controllable:
                with self._buffer_lock:
                    self._give_up(state, f"{exc} ({MAX_ATTEMPTS} attempts)")
            else:
                delay = FIRST_RETRY_DELAY * 2 ** min(state.failures - 1, MAX_ATTEMPTS)
                state.next_attempt = time.monotonic() + min(delay, MAX_RETRY_DELAY)
                if state.failures == 1:
                    logger.warning(
                        "Ghostwatch does not take events right now (%s); the agent continues, events will be retried",
                        exc,
                    )

    def _keep_only_logs(self, state: _RunState, refusal: _AlreadyEnded) -> None:
        """Drop what Ghostwatch no longer takes. Raises the refusal again if that leaves nothing to drop."""
        with self._buffer_lock:
            logs = [e for e in state.pending if e["type"] == "log" and e["seq"] != refusal.rejected_seq]
            dropped = len(state.pending) - len(logs)
            if not dropped:
                raise refusal
            state.pending = deque(logs)
            state.logs_only = True
        logger.warning(
            "Ghostwatch: dropped %d event(s) of a run and records only its log lines from now on: %s",
            dropped,
            refusal,
        )

    def _give_up(self, state: _RunState, reason: str) -> None:
        """Caller holds the buffer lock."""
        dropped = len(state.pending)
        state.pending.clear()
        state.dead = True
        logger.warning(
            "Ghostwatch: dropped %d event(s) of a run and stopped recording it: %s", dropped, reason
        )

    def _create_execution(self, run: Any, deadline: float | None) -> str:
        known_before = self._agent_id is not None
        if not known_before:
            self._agent_id = self._create("/agents", self.agent.to_payload(), deadline)
        try:
            payload = run.create_payload()
        except Exception as exc:  # it never can be sent, and trying again would hold up every other run
            raise _Rejected(f"its start can't be described: {type(exc).__name__}") from None
        try:
            return self._create(
                "/executions", {"agent_id": self._agent_id, **payload}, deadline, key=run.start_key
            )
        except _NotFound:
            self._agent_id = None
            if not known_before:
                raise
        return self._create_execution(run, deadline)  # the database was emptied: register the agent again

    def _create(
        self, path: str, body: dict[str, Any], deadline: float | None, *, key: str | None = None
    ) -> str:
        created = self._request("POST", path, body, deadline, key).get("id")
        if not isinstance(created, str):
            raise _Unavailable(f"wrong answer from {self.api_url}{path}: it has no id")
        return created

    def get(self, path: str) -> dict[str, Any]:
        """One GET on the calling thread. Raises when Ghostwatch is unreachable or refuses."""
        return self._request("GET", path, None, None)

    def _post(self, path: str, body: dict[str, Any], deadline: float | None) -> dict[str, Any]:
        return self._request("POST", path, body, deadline)

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        deadline: float | None,
        key: str | None = None,
    ) -> dict[str, Any]:
        try:
            data = json.dumps(body).encode("utf-8") if body is not None else None
        except Exception as exc:  # it never can be sent, and trying again would hold up every other run
            raise _Rejected(f"not JSON: {exc}") from None
        timeout = self.timeout
        if deadline is not None:
            timeout = max(min(timeout, deadline - time.monotonic()), 0.1)
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
        if key is not None:
            headers["Idempotency-Key"] = key
        request = urllib.request.Request(
            self.api_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with self._urlopen(request, timeout=timeout) as response:
                body = response.read(MAX_ANSWER_BYTES + 1)
            if len(body) > MAX_ANSWER_BYTES:
                raise ValueError(f"the answer is larger than {MAX_ANSWER_BYTES} bytes")
            answer = json.loads(body)
            if not isinstance(answer, dict):
                raise ValueError("the answer is not a JSON object")
            return answer
        except urllib.error.HTTPError as exc:
            error = _error_body(exc)
            message = f"HTTP {exc.code} from {self.api_url}{path}: {error.get('message') or 'no error body'}"
            message += _first_problem(error)
            if exc.code >= 500 or exc.code == 429:
                raise _Unavailable(message) from None
            if error.get("code") == "execution_already_terminal":
                raise _AlreadyEnded(message, (error.get("details") or {}).get("rejected_seq")) from None
            raise (_NotFound if error.get("code") == "not_found" else _Rejected)(message) from None
        except OSError as exc:  # connection refused, DNS, timeout
            raise _Unavailable(f"unreachable at {self.api_url}{path}: {type(exc).__name__}: {exc}") from None
        except (
            ValueError,
            http.client.HTTPException,
        ) as exc:  # not Ghostwatch's answer, perhaps not its address
            raise _Unavailable(
                f"wrong answer from {self.api_url}{path}: {type(exc).__name__}: {exc}"
            ) from None


def _error_body(exc: urllib.error.HTTPError) -> dict[str, Any]:
    """`error` of the response: `code`, `message` and `details`. Something else may have answered instead."""
    try:
        return dict(json.loads(exc.read(MAX_ANSWER_BYTES))["error"])
    except Exception:
        return {"message": exc.reason if isinstance(exc.reason, str) else None}
    finally:
        exc.close()


def _first_problem(error: dict[str, Any]) -> str:
    """Which field Ghostwatch refused and why, or nothing if it doesn't say."""
    try:
        problem = error["details"][0]
        return f" {'.'.join(map(str, problem['loc'][1:]))}: {problem['msg']}"[:300]
    except Exception:
        return ""


class NullTransport:
    """Used before `init()`: the agent still runs, nothing is recorded."""

    settings = None

    def start_over_in_child(self) -> None:
        pass

    def open(self, run: Any) -> None:
        return None

    def enqueue(self, run: Any, event: dict[str, Any], *, terminal: bool = False) -> None:
        return None

    def flush(self, timeout: float = 5.0) -> bool:
        return True

    def pending_count(self) -> int:
        return 0

    def close(self) -> None:
        pass
