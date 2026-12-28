"""Pause, resume and instruct with the real SDK and the real API, including the backend dying mid-pause."""

import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import ghostwatch as gw
import httpx2
import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import new_session
from app.models import Execution, RunControl
from app.schemas.run_control import Intervention, InterventionCreate
from app.services import control as service
from app.services import ingest
from app.timeutil import utcnow
from tests.conftest import empty_tables, reset_sdk
from tests.factories import (
    make_agent,
    make_controllable_execution,
    make_execution,
    make_intervention,
    make_participant,
    make_share_link,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
FOREVER = 60.0  # a limit no test reaches


def wait_for(condition: Callable[[], bool], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture(autouse=True)
def fast_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same behaviour as in production, with shorter waits between attempts."""
    monkeypatch.setattr(gw.control, "POLL_INTERVAL", 0.05)
    monkeypatch.setattr(gw.control, "MAX_POLL_INTERVAL", 0.2)
    monkeypatch.setattr(gw.client, "MAX_RETRY_DELAY", 0.2)


def init_sdk(api_url: str) -> None:
    gw.init(
        agent=gw.Agent(slug="support-triage", name="Support Triage"),
        api_url=api_url,
        api_key=get_settings().ghostwatch_api_key,
        flush_interval=0.02,
    )


class Tools:
    """`calls` lists the tools whose code really ran, which is what matters for a side effect."""

    def __init__(self) -> None:
        self.calls: list[str] = []

        @gw.tool(side_effects=False)
        def lookup() -> None:
            self.calls.append("lookup")

        @gw.tool(side_effects=True)
        def refund() -> None:
            self.calls.append("refund")

        self.lookup, self.refund = lookup, refund


class Agent:
    """A controllable agent on its own thread, so that the test can be the person controlling it."""

    def __init__(self, body: Callable[[Any], Any], **limits: float) -> None:
        self.error: BaseException | None = None
        self.result: Any = None
        self._thread = threading.Thread(target=self._run, args=(body, limits), daemon=True)
        self._thread.start()
        assert wait_for(lambda: gw.last_execution() is not None and gw.last_execution().id is not None)
        self.execution_id: str = gw.last_execution().id

    def _run(self, body: Callable[[Any], Any], limits: dict[str, float]) -> None:
        try:
            with gw.execution(
                controllable=True, **{"max_pause_s": FOREVER, "unreachable_s": FOREVER, **limits}
            ) as run:
                self.result = body(run)
        except BaseException as exc:
            self.error = exc

    def finish(self, timeout: float = 10.0) -> Any:
        self._thread.join(timeout)
        assert not self._thread.is_alive(), "the agent is still held"
        if self.error is not None:
            raise self.error
        assert gw.flush() is True
        return self.result


class Controller:
    """The person who claimed the run's controller link. What they see is what the API answers."""

    def __init__(self, api_url: str, execution_id: str) -> None:
        self.url = f"{api_url}/executions/{execution_id}"
        with new_session() as session:
            link = make_share_link(session, session.get(Execution, execution_id), role="controller")
            self.participant = make_participant(session, link)
            session.commit()
        self.requests = 0

    def ask(self, action: str, text: str | None = None) -> Intervention:
        self.requests += 1
        body = InterventionCreate(action=action, text=text, client_request_id=f"req-{self.requests}")
        with new_session() as session:
            return service.create_intervention(session, self.participant, body)[0]

    def get(self, path: str) -> Any:
        response = httpx2.get(f"{self.url}/{path}", timeout=10)
        assert response.status_code == 200, response.text
        return response.json()

    def state_is(self, state: str) -> bool:
        return self.get("control")["state"] == state

    def control_events(self) -> list[dict]:
        events, total = [], 1
        while len(events) < total:
            page = self.get(f"events?limit=200&offset={len(events)}")
            events, total = events + page["items"], page["total"]
        return [event for event in events if event["type"].startswith("control.")]


# -- the backend dies while the agent is paused ----------------------------------------------------


class Backend:
    """The real API in a process of its own, so that it can really be killed."""

    def __init__(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/api/v1"
        self._process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        # DATABASE_URL and the key come from the environment, where conftest.py put the test ones.
        command = ["uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.port)]
        self._process = subprocess.Popen(
            [sys.executable, "-m", *command, "--log-level", "warning"],
            cwd=BACKEND_DIR,
            env={**os.environ, "SWEEPER_INTERVAL_SECONDS": "1"},
        )
        assert wait_for(self._is_up, timeout=60), "the backend did not start"

    def _is_up(self) -> bool:
        assert self._process.poll() is None, "the backend exited"
        try:
            return httpx2.get(f"{self.url}/health", timeout=1).status_code == 200
        except httpx2.HTTPError:
            return False

    def kill(self) -> None:
        if self._process is not None:
            self._process.kill()  # SIGKILL: no shutdown code runs, open connections just break
            self._process.wait(10)
            self._process = None


@pytest.fixture
def backend(migrated_database: None) -> Iterator[Backend]:
    process = Backend()
    process.start()
    try:
        yield process
    finally:
        reset_sdk()
        process.kill()
        empty_tables()


def an_hour_passes(session: Session, execution_id: str) -> str:
    """Make the outage look an hour long. Returns a run that really is stale, to see a sweep happen."""
    hour = timedelta(hours=1)
    session.execute(
        update(Execution)
        .where(Execution.id == execution_id)
        .values(last_event_at=Execution.last_event_at - hour)
    )
    session.execute(
        update(RunControl)
        .where(RunControl.execution_id == execution_id)
        .values(sdk_last_poll_at=RunControl.sdk_last_poll_at - hour, held_since=RunControl.held_since - hour)
    )
    dead = make_execution(
        session, make_agent(session), started_at=utcnow() - hour, last_event_at=utcnow() - hour
    )
    session.commit()
    return dead.id


def test_what_an_agent_did_during_an_outage_survives_its_timeout(
    backend: Backend, caplog: pytest.LogCaptureFixture
) -> None:
    init_sdk(backend.url)
    tools = Tools()
    killed = threading.Event()

    def body(run: Any) -> None:
        with run.step("export"):
            assert killed.wait(10)
        tools.lookup()

    agent = Agent(body)
    dana = Controller(backend.url, agent.execution_id)
    assert wait_for(lambda: dana.get("trace")["steps"] != [])
    backend.kill()
    killed.set()
    agent._thread.join(10)  # the run ends while nobody hears of it
    with new_session() as session:
        an_hour_passes(session, agent.execution_id)
        assert ingest.time_out_if_stale(session, agent.execution_id, utcnow()) is True
    backend.start()
    agent.finish()

    trace = dana.get("trace")
    assert trace["execution"]["status"] == "timed_out"
    assert [(step["name"], step["status"]) for step in trace["steps"]] == [
        ("export", "completed"),
        ("lookup", "completed"),
    ]
    assert [event["type"] for event in dana.get("events")["items"]] == [
        "step.started", "execution.timed_out",
        "step.completed", "step.started", "step.completed", "execution.completed",
    ]  # fmt: skip
    assert not any("dropped" in record.getMessage() for record in caplog.records)


def test_the_backend_dying_mid_pause_leaves_side_effects_blocked(backend: Backend) -> None:
    init_sdk(backend.url)
    tools = Tools()
    killed, went_on_alone, back = threading.Event(), threading.Event(), threading.Event()

    def body(run: Any) -> gw.SideEffectBlocked:
        while not killed.is_set():
            with run.step("work"):  # keeps reaching checkpoints, so the pause takes hold here
                time.sleep(0.01)
        tools.lookup()
        with pytest.raises(gw.SideEffectBlocked) as blocked:
            tools.refund()
        went_on_alone.set()
        assert back.wait(30)
        tools.refund()
        return blocked.value

    agent = Agent(body, unreachable_s=1.0)
    dana = Controller(backend.url, agent.execution_id)
    dana.ask("pause")
    assert wait_for(lambda: dana.state_is("paused"))

    backend.kill()  # while the agent is being held
    killed.set()
    assert went_on_alone.wait(10), agent.error
    assert tools.calls == ["lookup"]  # the refund did not happen

    with new_session() as session:
        dead = an_hour_passes(session, agent.execution_id)
    backend.start()
    assert wait_for(lambda: dana.state_is("pause_expired"))  # what happened meanwhile arrives late
    with new_session() as session:
        status = select(Execution.status).where(Execution.id == dead)
        assert wait_for(lambda: session.scalar(status) == "timed_out")  # a sweep has run
        status = select(Execution.status).where(Execution.id == agent.execution_id)
        # The run is back, so it is spared. That a slower SDK gets the time to come back is tested in
        # test_sweeper.py: this one reconnects too fast to depend on it.
        assert session.scalar(status) == "running"

    back.set()
    assert wait_for(lambda: dana.state_is("paused")), "not held again"
    time.sleep(0.3)
    assert tools.calls == ["lookup"]  # Ghostwatch being back is not a resume
    dana.ask("resume")
    blocked = agent.finish()
    assert tools.calls == ["lookup", "refund"]
    assert (blocked.reason, blocked.tool_name) == ("ghostwatch_unreachable", "refund")

    # The record is complete, although the backend was away for part of it.
    events = dana.control_events()
    assert [event["type"] for event in events] == [
        "control.paused", "control.pause_expired", "control.paused", "control.resumed",
    ]  # fmt: skip
    control = dana.get("control")
    assert control["state"] == "running"
    assert control["paused_ms"] == sum(event["payload"].get("paused_ms", 0) for event in events)
    pause, resume = dana.get("interventions")["items"]
    assert (pause["status"], pause["confirmed_by_seq"]) == ("confirmed", events[0]["seq"])
    assert (resume["status"], resume["confirmed_by_seq"]) == ("confirmed", events[3]["seq"])

    trace = dana.get("trace")
    assert trace["execution"]["status"] == "completed"
    refunds = [step for step in trace["steps"] if step["tool_name"] == "refund"]
    assert [step["status"] for step in refunds] == ["failed", "completed"]
    assert refunds[0]["error"]["type"] == "SideEffectBlocked"


# -- the backend stays up --------------------------------------------------------------------------


def test_a_pause_that_expires_leaves_side_effects_blocked(live_api: str) -> None:
    init_sdk(live_api)
    tools = Tools()
    expired, tried, resumed = threading.Event(), threading.Event(), threading.Event()

    def body(run: Any) -> str:
        while not expired.is_set():
            with run.step("work"):
                time.sleep(0.01)
        tools.lookup()
        with pytest.raises(gw.SideEffectBlocked) as blocked:
            tools.refund()
        tried.set()
        assert resumed.wait(10)
        assert wait_for(lambda: gw.flush() and dana.state_is("running"))
        tools.refund()
        return blocked.value.reason

    agent = Agent(body, max_pause_s=0.3)
    dana = Controller(live_api, agent.execution_id)
    dana.ask("pause")
    assert wait_for(lambda: dana.state_is("pause_expired"))
    expired.set()
    assert tried.wait(10), agent.error
    assert tools.calls == ["lookup"]
    dana.ask("resume")
    resumed.set()
    assert agent.finish() == "max_pause"
    assert tools.calls == ["lookup", "refund"]
    assert [event["type"] for event in dana.control_events()] == [
        "control.paused", "control.pause_expired", "control.resumed",
    ]  # fmt: skip


def test_an_instruction_reaches_the_agent_and_is_shown_as_read(live_api: str) -> None:
    init_sdk(live_api)

    def body(run: Any) -> list[str]:
        received: list[str] = []
        assert wait_for(lambda: received.extend(run.instructions()) or bool(received))
        return received

    agent = Agent(body)
    dana = Controller(live_api, agent.execution_id)
    dana.ask("instruct", "Escalate billing questions — don't reply yourself.")
    assert agent.finish() == ["Escalate billing questions — don't reply yourself."]
    (row,) = dana.get("interventions")["items"]
    received, read = dana.control_events()
    assert (row["status"], row["confirmed_by_seq"], row["read_by_seq"]) == (
        "confirmed", received["seq"], read["seq"],
    )  # fmt: skip


def test_many_quick_pauses_while_events_stream_in(live_api: str) -> None:
    """Requests, polls and batches of events all lock the same run; none may deadlock or get lost."""
    init_sdk(live_api)
    done = threading.Event()

    def body(run: Any) -> None:
        while not done.is_set():
            with run.step("work"):
                time.sleep(0.001)

    agent = Agent(body)
    dana = Controller(live_api, agent.execution_id)
    cycles = 8
    for cycle in range(cycles):
        dana.ask("pause")
        if cycle % 2:
            assert wait_for(lambda: dana.state_is("paused"))
        dana.ask("resume")  # every other time without waiting for the pause to take hold
        assert wait_for(lambda: dana.state_is("running"))
    done.set()
    agent.finish()

    rows = dana.get("interventions")["items"]
    assert [row["ordinal"] for row in rows] == list(range(1, 2 * cycles + 1))
    assert all(row["status"] == "confirmed" for row in rows if row["action"] == "resume")
    assert all(row["status"] in ("confirmed", "cancelled") for row in rows if row["action"] == "pause")
    events = dana.control_events()
    control, trace = dana.get("control"), dana.get("trace")
    assert control["paused_ms"] == sum(event["payload"].get("paused_ms", 0) for event in events)
    assert trace["execution"]["status"] == "completed"
    assert all(step["status"] == "completed" for step in trace["steps"])


def test_a_poll_does_not_wait_for_a_batch_that_is_being_ingested(live_api: str) -> None:
    """Otherwise a slow batch would look like an unreachable Ghostwatch to a paused agent."""
    with new_session() as session:
        execution = make_controllable_execution(session, started_at=utcnow(), last_event_at=utcnow())
        person = make_participant(session, make_share_link(session, execution, role="controller"))
        pause = make_intervention(session, execution, person)
        execution_id, pause_id = execution.id, pause.id
        session.commit()

    def poll() -> list[str]:
        response = httpx2.get(
            f"{live_api}/executions/{execution_id}/commands",
            headers={"Authorization": f"Bearer {get_settings().ghostwatch_api_key}"},
            timeout=3,
        )
        assert response.status_code == 200, response.text
        return [command["intervention_id"] for command in response.json()["commands"]]

    with new_session() as session:
        # What ingestion does first, for as long as its batch takes.
        session.execute(select(Execution).where(Execution.id == execution_id).with_for_update())
        assert poll() == [pause_id]  # the poll that delivers it writes more than the ones after it
        assert poll() == [pause_id]
        session.rollback()
