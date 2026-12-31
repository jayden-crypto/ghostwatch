"""Background transport: batches events and sends them without ever blocking or failing the agent.

Every network call happens on a daemon thread (or inside an explicit, time-bounded `flush`). While
Ghostwatch is unreachable, events wait and are retried for as long as the process lives. Only what doesn't fit
is dropped: at most 10,000 events of a run wait, and its end. A log line says how many are missing, and where. If all runs together wait with more than 50,000, the oldest run that has ended is dropped, with a
warning. When Ghostwatch has timed a run out that is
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
MAX_PENDING = 50_000  # of all runs together
FIRST_RETRY_DELAY = 0.5  # seconds; it doubles from one try to the next
MAX_RETRY_DELAY = 5.0
STEP_ENDS = ("step.completed", "step.failed")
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


class _Unreachable(_Unavailable):
    """There was no answer at all, so there is none for the other runs either."""


class _RunState:
    def __init__(self, run: Any) -> None:
        self.run = run
        self.pending: deque[dict[str, Any]] = deque()
        self.closed = False  # the terminal event has been queued
        self.dead = False  # given up on: further events are dropped
        self.logs_only = False  # Ghostwatch ended the run before the agent did
        self.failures = 0  # in a row
        self.missing: dict[str, Any] | None = (
            None  # the last one waiting, a log line in place of missing events
        )
        self.missing_count = 0
        self.unstarted: set[str] = set()  # steps whose start is missing: Ghostwatch would refuse their end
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
            described = json.dumps(agent.to_payload())  # as it is now: the agent may change it later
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
        self._sending: _RunState | None = None
        self._lost = False  # events were dropped since the last flush ended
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
        self._sending = None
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
                self._lost = True
                return
            is_full = len(state.pending) >= MAX_PENDING_PER_RUN
            is_orphan = event["type"] in STEP_ENDS and event["payload"]["step_id"] in state.unstarted
            if (
                is_full or is_orphan
            ) and not terminal:  # without its end, the run would look like one that hangs
                self._leave_out(state, event)
                return
            state.pending.append(event)
            state.missing = None
            state.closed = state.closed or terminal
            if terminal or len(state.pending) % 100 == 0:
                self._make_room()
            should_wake = terminal or len(state.pending) >= self.batch_size
        self._ensure_thread()
        if should_wake:
            self._wake.set()

    def _leave_out(self, state: _RunState, event: dict[str, Any]) -> None:
        """Caller holds the buffer lock. A log line with the number of the first missing event says how many follow."""
        self._lost = True
        step_id = event["payload"].get("step_id")
        if event["type"] == "step.started":
            state.unstarted.add(step_id)
        elif event["type"] in STEP_ENDS:
            state.unstarted.discard(step_id)
        if state.missing is None:
            state.missing = {**event, "type": "log", "payload": {"level": "warning", "step_id": None}}
            state.missing_count = 0
            state.pending.append(state.missing)
        state.missing_count += 1
        state.missing["payload"]["message"] = (
            f"{state.missing_count} event(s) from here on are missing: too many were waiting for Ghostwatch"
        )

    def _make_room(self) -> None:
        """Caller holds the buffer lock."""
        if sum(len(state.pending) for state in self._states) <= MAX_PENDING:
            return
        # Not the one being sent: it may just have been created, and without its events it would seem to hang.
        candidates = (s for s in self._states if s.closed and s.pending and s is not self._sending)
        oldest = next(candidates, None)
        if oldest is not None:
            self._give_up(oldest, f"more than {MAX_PENDING} events are waiting to be sent")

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

        Returns True if everything was sent, and False if something still waits or was dropped since the last call.
        An agent often ends right after this, so there may be no later try.

        The background thread does the sending. Not every step of a request can be given a time limit (looking up
        the server's name can't, nor can an answer that comes in small pieces), but waiting for the thread can.
        """
        with self._buffer_lock:
            if not self._states:
                return self._nothing_lost()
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
                    with self._buffer_lock:
                        return self._nothing_lost() and not any(state.pending for state in self._states)
                time.sleep(delay)
                delay = min(delay * 2, MAX_RETRY_DELAY)

    def _nothing_lost(self) -> bool:
        """Caller holds the buffer lock. Each loss is reported once."""
        lost, self._lost = self._lost, False
        return not lost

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
            if not waiting or not (force or time.monotonic() >= state.next_attempt):
                continue
            with self._buffer_lock:
                if state.dead:
                    continue
                self._sending = state
            try:
                reachable = self._send_run(state, deadline)
            finally:
                with self._buffer_lock:
                    self._sending = None
            if not reachable:
                break
        with self._buffer_lock:
            finished = [state for state in self._states if state.closed and not state.pending]
            for state in finished:
                self._states.remove(state)
                del self._by_run[id(state.run)]

    def _send_run(self, state: _RunState, deadline: float | None) -> bool:
        """Returns False if Ghostwatch can't be reached, so that the other runs don't each wait for that in turn."""
        try:
            if state.run.id is None:
                state.run.id = self._create_execution(state.run, deadline)
            while True:
                with self._buffer_lock:
                    batch = list(state.pending)[:MAX_EVENTS_PER_REQUEST]
                    if batch and batch[-1] is state.missing:
                        state.missing = None  # it is on its way, so it can't count any further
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
                state.failures = 0
            state.failures = 0
        except _Rejected as exc:
            with self._buffer_lock:
                self._give_up(state, str(exc))
        except _Unavailable as exc:
            state.failures += 1
            delay = FIRST_RETRY_DELAY * 2 ** min(state.failures - 1, 10)
            state.next_attempt = time.monotonic() + min(delay, MAX_RETRY_DELAY)
            if state.failures == 1:
                logger.warning(
                    "Ghostwatch does not take events right now (%s); the agent continues, events will be retried",
                    exc,
                )
            return not isinstance(exc, _Unreachable)
        return True

    def _keep_only_logs(self, state: _RunState, refusal: _AlreadyEnded) -> None:
        """Drop what Ghostwatch no longer takes. Raises the refusal again if that leaves nothing to drop."""
        with self._buffer_lock:
            logs = [e for e in state.pending if e["type"] == "log" and e["seq"] != refusal.rejected_seq]
            dropped = len(state.pending) - len(logs)
            if not dropped:
                raise refusal
            state.pending = deque(logs)
            state.logs_only = self._lost = True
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
        self._lost = self._lost or dropped > 0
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
            raise _Unreachable(f"unreachable at {self.api_url}{path}: {type(exc).__name__}: {exc}") from None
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
