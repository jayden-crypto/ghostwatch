"""Pause, resume and instructions: what a controllable run does, above all when a pause goes wrong."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from conftest import AGENT, API_KEY, StubApi, closed_port_url, wait_for

import ghostwatch as gw
from ghostwatch import client, control
from ghostwatch.replay import ReplaySession, replaying

FOREVER = 60.0  # a limit no test reaches


class Agent:
    """An agent running on its own thread, so that the test can act as the person controlling it."""

    def __init__(self, body: Callable[[], Any]) -> None:
        self.result: Any = None
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, args=(body,), daemon=True)
        self._thread.start()

    def _run(self, body: Callable[[], Any]) -> None:
        try:
            self.result = body()
        except BaseException as exc:
            self.error = exc

    def finish(self, timeout: float = 5.0) -> Any:
        self._thread.join(timeout)
        assert not self._thread.is_alive(), "the agent is still held"
        if self.error is not None:
            raise self.error
        return self.result


class Tools:
    """One tool of each kind. `calls` lists the ones that really ran."""

    def __init__(self) -> None:
        self.calls: list[str] = []

        @gw.tool(side_effects=False)
        def lookup() -> str:
            self.calls.append("lookup")
            return "found"

        @gw.tool(side_effects=True)
        def refund() -> str:
            self.calls.append("refund")
            return "refunded"

        @gw.tool
        def undeclared() -> str:
            self.calls.append("undeclared")
            return "done"

        self.lookup, self.refund, self.undeclared = lookup, refund, undeclared


@pytest.fixture
def tools() -> Tools:
    return Tools()


@pytest.fixture(autouse=True)
def fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control, "POLL_INTERVAL", 0.02)
    monkeypatch.setattr(control, "MAX_POLL_INTERVAL", 0.05)
    monkeypatch.setattr(client, "MAX_RETRY_DELAY", 0.05)


@pytest.fixture
def live(api: StubApi) -> StubApi:
    """The SDK sending in the background, as it does in a real agent."""
    init(api.url)
    return api


def init(url: str, timeout: float = 10.0) -> None:
    """The timeout is long because the stub, unlike the real server, keeps a batch twice if it is sent again."""
    gw.init(agent=AGENT, api_url=url, api_key=API_KEY, flush_interval=0.02, timeout=timeout)


def of_type(events: list[dict[str, Any]], *types: str) -> list[dict[str, Any]]:
    return [event for event in events if event["type"] in types]


def control_events(events: list[dict[str, Any]]) -> list[str]:
    return [
        event["type"].removeprefix("control.") for event in events if event["type"].startswith("control.")
    ]


def seen(api: StubApi, type: str, count: int = 1) -> bool:
    return wait_for(lambda: len(of_type(api.events(), type)) >= count)


def polled(api: StubApi) -> None:
    """Wait until the SDK has certainly seen every command given so far."""
    polls = api.polls
    assert wait_for(lambda: api.polls >= polls + 2)


# -- opting in -------------------------------------------------------------------------------------


def test_an_ordinary_run_never_polls_and_ignores_commands(live: StubApi, tools: Tools) -> None:
    live.command("pause")
    with gw.execution() as run:
        assert gw.flush() is True
        time.sleep(0.1)
        tools.refund()
        assert run.instructions() == []
    assert gw.flush() is True
    assert live.polls == 0
    assert "controllable" not in live.posts("/executions")[0]
    assert control_events(live.events()) == []


def test_a_controllable_run_exists_before_its_first_event(live: StubApi) -> None:
    with gw.execution(controllable=True) as run:
        assert wait_for(lambda: run.id is not None)
        assert live.events() == []
        assert live.posts("/executions")[0]["controllable"] is True
    assert gw.flush() is True
    assert len(live.posts("/executions")) == 1


def test_a_replay_is_never_controllable(live: StubApi, tools: Tools) -> None:
    call = {
        "step_type": "tool_call",
        "tool_name": "refund",
        "step_name": "refund",
        "occurrence": 1,
        "output": "recorded",
        "error": None,
    }
    session = ReplaySession(
        {
            "replay": {"id": "rpl_" + "1" * 32, "mode": "sandbox", "side_effects_authorized": False},
            "bundle": {
                "original_execution": {"id": "exe_" + "2" * 32, "input": {}},
                "recorded_calls": [call],
            },
        }
    )
    live.command("pause")
    with replaying(session), gw.execution(controllable=True):
        assert gw.flush() is True
        time.sleep(0.1)
        assert tools.refund() == "recorded"
    assert gw.flush() is True
    assert live.polls == 0 and tools.calls == []
    assert "controllable" not in live.posts("/executions")[0]


@pytest.mark.parametrize("limits", [{"max_pause_s": 0}, {"unreachable_s": -1}, {"max_pause_s": float("nan")}])
def test_limits_must_be_positive(limits: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="must be positive"):
        gw.execution(controllable=True, **limits)


def test_a_controllable_run_without_init_just_runs(tools: Tools) -> None:
    with gw.execution(controllable=True) as run:
        assert tools.refund() == "refunded"
        assert run.instructions() == []


# -- pause and resume ------------------------------------------------------------------------------


def test_a_pause_holds_the_next_step_until_a_resume(live: StubApi, tools: Tools) -> None:
    started, go_on = threading.Event(), threading.Event()

    def body() -> None:
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER) as run:
            with run.step("think", type="reasoning") as step:
                started.set()
                go_on.wait(5)
                step.output = "finished"  # a pause never interrupts what is already running
            tools.refund()

    agent = Agent(body)
    assert started.wait(5)
    pause_id = live.command("pause")
    polled(live)
    assert control_events(live.events()) == []  # requested, but the agent has not reached a checkpoint
    go_on.set()
    assert seen(live, "control.paused")
    time.sleep(0.15)
    assert tools.calls == []
    resume_id = live.command("resume")
    agent.finish()
    assert tools.calls == ["refund"]
    assert gw.flush() is True

    events = live.events()
    assert [event["seq"] for event in events] == list(range(1, 8))
    assert [event["type"] for event in events] == [
        "step.started", "step.completed",
        "control.paused", "control.resumed",
        "step.started", "step.completed",
        "execution.completed",
    ]  # fmt: skip
    paused, resumed = events[2]["payload"], events[3]["payload"]
    assert paused == {"intervention_id": pause_id, "before": {"step_type": "tool_call", "name": "refund"}}
    assert resumed["intervention_id"] == resume_id
    assert 150 <= resumed["paused_ms"] < 2000
    assert events[4]["timestamp"] >= events[3]["timestamp"]  # the hold is not part of the step


def test_a_resume_that_overtakes_the_pause_cancels_it(live: StubApi, tools: Tools) -> None:
    with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER) as run:
        with run.step("think"):
            assert wait_for(lambda: live.polls > 0)
            live.command("pause")
            polled(live)
            resume_id = live.command("resume")
            polled(live)
        tools.refund()
    assert gw.flush() is True
    assert tools.calls == ["refund"]
    assert control_events(live.events()) == ["resumed"]
    (resumed,) = of_type(live.events(), "control.resumed")
    assert resumed["payload"] == {"intervention_id": resume_id, "paused_ms": 0}


def test_threads_of_one_run_share_one_hold(live: StubApi, tools: Tools) -> None:
    def body() -> None:
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER) as run:
            live.command("pause")
            polled(live)

            def work() -> None:
                with run.step("work"):
                    tools.calls.append("work")

            threads = [threading.Thread(target=work) for _ in range(5)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

    agent = Agent(body)
    assert seen(live, "control.paused")
    time.sleep(0.1)
    assert tools.calls == []
    live.command("resume")
    agent.finish()
    assert gw.flush() is True
    assert tools.calls == ["work"] * 5
    assert control_events(live.events()) == ["paused", "resumed"]


def test_a_pause_that_is_lost_blocks_tools_called_from_a_pool(live: StubApi, tools: Tools) -> None:
    with (
        gw.execution(controllable=True, max_pause_s=0.2, unreachable_s=FOREVER) as run,
        ThreadPoolExecutor(2) as pool,  # its threads are not told which run they work for
    ):
        live.command("pause")
        polled(live)
        lookup, refund = pool.submit(tools.lookup), pool.submit(tools.refund)
        assert isinstance(refund.exception(5), gw.SideEffectBlocked)
        assert lookup.result(5) == "found"
        assert refund.exception().execution_id == run.id
    assert tools.calls == ["lookup"]
    assert gw.flush() is True
    assert control_events(live.events()) == ["paused", "pause_expired"]


def test_a_run_that_requires_contact_does_nothing_outside_without_it(live: StubApi, tools: Tools) -> None:
    with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=0.3, require_contact=True) as run:
        polled(live)
        assert tools.refund() == "refunded"
        live.outage = 503
        time.sleep(0.5)
        assert tools.lookup() == "found"
        with pytest.raises(gw.SideEffectBlocked, match="unreachable") as blocked:
            tools.refund()
        assert blocked.value.reason == "no_contact"
        live.outage = None
        polled(live)
        assert tools.refund() == "refunded"
        assert run.id is not None
    assert tools.calls == ["refund", "lookup", "refund"]


def test_a_paused_async_tool_leaves_the_event_loop_free(live: StubApi) -> None:
    ran = []

    @gw.tool
    async def refund() -> str:
        ran.append("refund")
        return "refunded"

    async def agent() -> int:
        beats = 0
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER):
            live.command("pause")
            await asyncio.to_thread(polled, live)
            call = asyncio.create_task(refund())
            for _ in range(10):  # another task of the same loop, such as a heartbeat
                await asyncio.sleep(0.01)
                beats += 1
            assert ran == []
            live.command("resume")
            assert await asyncio.wait_for(call, 5) == "refunded"
        return beats

    assert asyncio.run(agent()) == 10
    assert gw.flush() is True
    assert control_events(live.events()) == ["paused", "resumed"]


def test_a_pause_that_is_lost_blocks_async_tools(live: StubApi) -> None:
    ran = []

    @gw.tool
    async def refund() -> None:
        ran.append("refund")

    async def agent() -> None:
        with gw.execution(controllable=True, max_pause_s=0.2, unreachable_s=FOREVER):
            call = refund()  # made before the pause, but it only starts when it is awaited
            live.command("pause")
            polled(live)
            with pytest.raises(gw.SideEffectBlocked):
                await call

    asyncio.run(agent())
    assert ran == []


def test_a_run_that_ends_during_a_hold_releases_its_other_threads(live: StubApi, tools: Tools) -> None:
    outcomes: list[Any] = []

    def held(run: gw.Execution) -> None:
        try:
            with run.step("refund", type="tool_call"):
                outcomes.append("ran")
        except gw.SideEffectBlocked as exc:
            outcomes.append(exc.reason)

    with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER) as run:
        live.command("pause")
        polled(live)
        thread = threading.Thread(target=held, args=(run,))
        thread.start()
        assert seen(live, "control.paused")
    thread.join(5)
    assert not thread.is_alive()
    assert outcomes == ["execution_ended"]


# -- a pause that cannot be resolved (change A) ----------------------------------------------------


def try_everything(run: gw.Execution, tools: Tools) -> dict[str, str]:
    """Reach every kind of checkpoint once. Returns what happened at each."""
    outcomes = {}

    def attempt(name: str, call: Callable[[], Any]) -> None:
        try:
            call()
            outcomes[name] = "ran"
        except gw.SideEffectBlocked as exc:
            assert exc.tool_name == name and exc.execution_id == run.id and name in str(exc)
            outcomes[name] = exc.reason

    def manual(name: str, type: str, **options: Any) -> None:
        with run.step(name, type=type, **options):
            tools.calls.append(name)

    attempt("plan", lambda: manual("plan", "reasoning"))
    attempt("model", lambda: manual("model", "llm_call"))
    attempt("lookup", tools.lookup)
    attempt("refund", tools.refund)
    attempt("undeclared", tools.undeclared)
    attempt("manual", lambda: manual("manual", "tool_call"))
    attempt("read", lambda: manual("read", "tool_call", metadata={"side_effects": False}))
    return outcomes


SAFE = ["plan", "model", "lookup", "read"]
UNSAFE = ["refund", "undeclared", "manual"]


def assert_only_side_effects_were_blocked(outcomes: dict[str, str], tools: Tools, reason: str) -> None:
    assert outcomes == {name: "ran" for name in SAFE} | {name: reason for name in UNSAFE}
    assert sorted(tools.calls) == sorted(SAFE)  # a blocked tool was never called


def assert_blocked_steps_are_in_the_trace(events: list[dict[str, Any]]) -> None:
    names = {e["payload"]["step_id"]: e["payload"]["name"] for e in of_type(events, "step.started")}
    failed = of_type(events, "step.failed")
    assert [names[event["payload"]["step_id"]] for event in failed] == UNSAFE
    assert {event["payload"]["error"]["type"] for event in failed} == {"SideEffectBlocked"}


def test_an_expired_pause_blocks_side_effects_and_nothing_else(live: StubApi, tools: Tools) -> None:
    with gw.execution(controllable=True, max_pause_s=0.2, unreachable_s=FOREVER) as run:
        pause_id = live.command("pause")
        polled(live)
        outcomes = try_everything(run, tools)
        assert_only_side_effects_were_blocked(outcomes, tools, "max_pause")

        polled(live)  # still in contact, still not resumed: it stays blocked and is not held again
        with pytest.raises(gw.SideEffectBlocked, match=r"refund was not run.*limit of 0\.2 s"):
            tools.refund()

        resume_id = live.command("resume")
        assert seen(live, "control.resumed")
        assert tools.refund() == "refunded"
    assert gw.flush() is True

    events = live.events()
    assert control_events(events) == ["paused", "pause_expired", "resumed"]
    (expired,) = of_type(events, "control.pause_expired")
    assert expired["payload"]["intervention_id"] == pause_id
    assert expired["payload"]["reason"] == "max_pause"
    assert 200 <= expired["payload"]["paused_ms"] < 2000
    (resumed,) = of_type(events, "control.resumed")
    assert resumed["payload"] == {"intervention_id": resume_id, "paused_ms": 0}  # that hold was closed


def test_a_blocked_call_is_not_an_attempt(live: StubApi) -> None:
    """The tool never ran. The next real call goes on counting where the last real one stopped."""
    works = False

    @gw.tool
    def charge() -> str:
        if not works:
            raise RuntimeError("declined")
        return "charged"

    with gw.execution(controllable=True, max_pause_s=0.2, unreachable_s=FOREVER):
        with pytest.raises(RuntimeError):
            charge()
        live.command("pause")
        polled(live)
        for _ in range(2):
            with pytest.raises(gw.SideEffectBlocked):
                charge()
        live.command("resume")
        assert seen(live, "control.resumed")
        works = True
        charge()
    assert gw.flush() is True
    started = [event["payload"]["attempt"] for event in of_type(live.events(), "step.started")]
    assert started == [1, 2, 2, 2]


@pytest.mark.parametrize("status", [503, 401, 404])
def test_losing_contact_during_a_pause_blocks_side_effects(live: StubApi, tools: Tools, status: int) -> None:
    """A refused poll counts as lost contact too: either way a resume could not be seen."""
    with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=0.3) as run:
        live.command("pause")
        polled(live)
        live.outage = status
        outcomes = try_everything(run, tools)
        assert_only_side_effects_were_blocked(outcomes, tools, "ghostwatch_unreachable")


def test_a_hung_server_does_not_delay_the_limit(api: StubApi, tools: Tools) -> None:
    init(api.url, timeout=2.0)
    with gw.execution(controllable=True, max_pause_s=0.2, unreachable_s=FOREVER):
        api.command("pause")
        polled(api)
        api.hang_s = 1.0
        started = time.monotonic()
        with pytest.raises(gw.SideEffectBlocked):
            tools.refund()
        assert time.monotonic() - started < 0.8


def test_the_run_is_held_again_when_ghostwatch_returns_without_a_resume(live: StubApi, tools: Tools) -> None:
    lost, back = threading.Event(), threading.Event()

    def body() -> None:
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=0.3):
            pause()
            with pytest.raises(gw.SideEffectBlocked):
                tools.refund()
            tools.lookup()
            lost.set()
            assert back.wait(5)
            tools.refund()

    def pause() -> None:
        live.command("pause")
        polled(live)
        live.outage = 503

    agent = Agent(body)
    assert lost.wait(5)
    assert control_events(live.events()) == []  # nothing got through yet
    live.outage = None
    polled(live)
    back.set()
    assert seen(live, "control.paused", 2)
    time.sleep(0.1)
    assert tools.calls == ["lookup"]  # held again, not blocked with an error and not run
    live.command("resume")
    agent.finish()
    assert gw.flush() is True
    assert tools.calls == ["lookup", "refund"]

    events = live.events()
    assert control_events(events) == ["paused", "pause_expired", "paused", "resumed"]
    first, second = of_type(events, "control.paused")
    assert first["payload"]["intervention_id"] == second["payload"]["intervention_id"]
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))


def test_a_resume_made_during_the_outage_is_honoured_on_return(live: StubApi, tools: Tools) -> None:
    with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=0.2):
        live.command("pause")
        polled(live)
        live.outage = 503
        with pytest.raises(gw.SideEffectBlocked):
            tools.refund()
        live.command("resume")
        live.outage = None
        assert seen(live, "control.resumed")
        tools.refund()
    assert gw.flush() is True
    assert tools.calls == ["refund"]
    assert control_events(live.events()) == ["paused", "pause_expired", "resumed"]


def test_repeated_outages_cannot_stretch_a_pause_past_its_limit(live: StubApi, tools: Tools) -> None:
    held = 0.0
    with gw.execution(controllable=True, max_pause_s=0.5, unreachable_s=0.2):
        live.command("pause")
        polled(live)
        for _ in range(10):
            live.outage = 503
            started = time.monotonic()
            try:
                tools.refund()
            except gw.SideEffectBlocked as exc:
                held += time.monotonic() - started
                if exc.reason == "max_pause":
                    break
            live.outage = None
            polled(live)
        else:
            pytest.fail("the pause never reached its limit")
        assert 0.45 < held < 0.9
        live.outage = None
        polled(live)
        started = time.monotonic()
        with pytest.raises(gw.SideEffectBlocked):
            tools.refund()
        assert time.monotonic() - started < 0.1  # blocked at once: a used-up pause does not hold again


def test_a_recording_that_was_given_up_on_does_not_lift_the_pause(live: StubApi, tools: Tools) -> None:
    def body() -> None:
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER) as run:
            with run.step("first"):
                pass
            live.command("pause")
            polled(live)
            tools.refund()

    live.fail_next(1, 422)
    agent = Agent(body)
    time.sleep(0.4)
    assert tools.calls == []
    live.command("resume")
    agent.finish()
    assert tools.calls == ["refund"]
    assert live.events() == []  # as for any rejected run, nothing more is recorded


# -- evidence during an outage ---------------------------------------------------------------------


@pytest.mark.parametrize("controllable", [True, False])
def test_a_run_survives_a_long_outage(
    live: StubApi, tools: Tools, quick_retries: None, controllable: bool
) -> None:
    live.outage = 503
    with gw.execution(controllable=controllable) as run:
        tools.refund()  # not paused, so an unreachable Ghostwatch changes nothing for the agent
        assert wait_for(lambda: gw._sdk.transport._states[0].failures > 12)
        with run.step("later"):
            pass
    live.outage = None
    assert gw.flush() is True
    assert [event["seq"] for event in live.events()] == [1, 2, 3, 4, 5]


def test_a_controllable_agent_is_not_slowed_down_by_an_unreachable_ghostwatch(tools: Tools) -> None:
    init(closed_port_url(), timeout=0.5)
    started = time.monotonic()
    with gw.execution(controllable=True, unreachable_s=0.1):
        tools.lookup()
        time.sleep(0.2)
        tools.refund()
    assert time.monotonic() - started < 0.5
    assert tools.calls == ["lookup", "refund"]


# -- the backend dies mid-pause --------------------------------------------------------------------


class Backend:
    """Ghostwatch as a separate process that can really be killed. Its state outlives it."""

    def __init__(self, state: Path) -> None:
        self.state = state
        self.url = closed_port_url()
        self.commands: list[dict[str, Any]] = []
        self._save()
        self._process: subprocess.Popen[str] | None = None

    def start(self) -> None:
        port = self.url.split(":")[2].split("/")[0]
        script = Path(__file__).with_name("stub_process.py")
        self._process = subprocess.Popen(
            [sys.executable, str(script), port, str(self.state)], stdout=subprocess.PIPE, encoding="utf-8"
        )
        assert self._process.stdout.readline() == "ready\n"

    def kill(self) -> None:
        if self._process is not None:
            self._process.kill()  # SIGKILL: no goodbye, open connections just break
            self._process.wait(5)
            self._process.stdout.close()
            self._process = None

    def command(self, action: str) -> None:
        ordinal = len(self.commands) + 1
        self.commands.append(
            {"intervention_id": f"ivn_{ordinal:032x}", "ordinal": ordinal, "action": action, "text": None}
        )
        self._save()

    def _save(self) -> None:
        partial = self.state / "commands.tmp"
        partial.write_text(json.dumps(self.commands), encoding="utf-8")
        partial.replace(self.state / "commands.json")

    def polls(self) -> int:
        log = self.state / "polls.txt"
        return log.stat().st_size if log.exists() else 0

    def events(self) -> list[dict[str, Any]]:
        log = self.state / "events.jsonl"
        return (
            [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            if log.exists()
            else []
        )


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[Backend]:
    process = Backend(tmp_path)
    process.start()
    yield process
    process.kill()


def test_the_backend_dying_mid_pause_leaves_side_effects_blocked(
    backend: Backend, tools: Tools, caplog: pytest.LogCaptureFixture
) -> None:
    init(backend.url)
    killed, finished_alone, back = threading.Event(), threading.Event(), threading.Event()

    def body() -> dict[str, str]:
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=0.5) as run:
            while not killed.is_set():
                with run.step("work"):  # keeps reaching checkpoints, so the pause takes hold here
                    time.sleep(0.01)
            outcomes = try_everything(run, tools)
            finished_alone.set()
            assert back.wait(10)
            tools.refund()
            return outcomes

    with caplog.at_level(logging.WARNING, logger="ghostwatch"):
        agent = Agent(body)
        assert wait_for(lambda: backend.polls() > 0)
        backend.command("pause")
        assert wait_for(lambda: bool(of_type(backend.events(), "control.paused")))
        backend.kill()  # while the agent is being held
        killed.set()
        assert finished_alone.wait(5), agent.error
        assert sorted(tools.calls) == sorted(SAFE)
        assert any("side effects are blocked" in record.message for record in caplog.records)

        polls = backend.polls()
        backend.start()  # with the state it had, like the real server and its database
        assert wait_for(lambda: backend.polls() >= polls + 2)
        back.set()
        assert wait_for(lambda: len(of_type(backend.events(), "control.paused")) == 2), "not held again"
        time.sleep(0.1)
        assert "refund" not in tools.calls
        backend.command("resume")
        outcomes = agent.finish()
    assert tools.calls.pop() == "refund"  # allowed once someone had resumed the run
    assert_only_side_effects_were_blocked(outcomes, tools, "ghostwatch_unreachable")
    assert gw.flush() is True

    events = backend.events()
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))  # nothing was lost
    assert control_events(events) == ["paused", "pause_expired", "paused", "resumed"]
    assert_blocked_steps_are_in_the_trace(events)
    assert events[-1]["type"] == "execution.completed"


# -- instructions ----------------------------------------------------------------------------------


def test_instructions_are_handed_over_once_and_in_order(live: StubApi) -> None:
    with gw.execution(controllable=True) as run:
        first = live.command("instruct", "Escalate billing questions.")
        second = live.command("instruct", "Be brief.")
        assert seen(live, "control.instruction_received", 2)
        assert run.instructions() == ["Escalate billing questions.", "Be brief."]
        assert run.instructions() == []
        third = live.command("instruct", "Stop after this one.")
        assert seen(live, "control.instruction_received", 3)
        assert run.instructions() == ["Stop after this one."]
    assert gw.flush() is True
    events = live.events()
    received = [e["payload"] for e in of_type(events, "control.instruction_received")]
    assert received == [{"intervention_id": id} for id in (first, second, third)]
    read = [e["payload"] for e in of_type(events, "control.instruction_read")]
    assert read == [{"intervention_ids": [first, second]}, {"intervention_ids": [third]}]


def test_an_instruction_sent_during_a_pause_is_waiting_after_the_resume(live: StubApi) -> None:
    def body() -> list[str]:
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER) as run:
            live.command("pause")
            polled(live)
            with run.step("check for instructions"):
                return run.instructions()

    agent = Agent(body)
    assert seen(live, "control.paused")
    live.command("instruct", "Do not refund.")
    live.command("resume")
    assert agent.finish() == ["Do not refund."]


def test_an_instruction_cancels_the_call_that_a_pause_holds(live: StubApi, tools: Tools) -> None:
    """The agent decided on it before it could read the instruction, so it has to decide again."""

    def body() -> tuple[gw.SideEffectBlocked, list[str], str]:
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER) as run:
            live.command("pause")
            polled(live)
            with pytest.raises(gw.SideEffectBlocked, match="refund was not run: .*instruction") as caught:
                tools.refund()
            return caught.value, run.instructions(), tools.refund()

    agent = Agent(body)
    assert seen(live, "control.paused")
    live.command("instruct", "Do not refund.")
    live.command("resume")
    blocked, instructions, second = agent.finish()
    assert (blocked.reason, blocked.tool_name) == ("instruction", "refund")
    assert instructions == ["Do not refund."]
    assert second == "refunded" and tools.calls == ["refund"]  # only that one call was cancelled


def test_an_instruction_only_cancels_a_call_that_was_decided_without_it(live: StubApi, tools: Tools) -> None:
    def pause(*instructions: str) -> None:
        live.command("pause")
        for text in instructions:
            live.command("instruct", text)
        polled(live)

    def held(call: Callable[[], Any], *commands: tuple[str, str | None]) -> Any:
        """Makes the call, which the pause holds, and sends the commands while it is held."""
        before = len(of_type(live.events(), "control.paused"))

        def person() -> None:
            wait_for(lambda: len(of_type(live.events(), "control.paused")) > before)
            for command in commands:
                live.command(*command)

        helper = threading.Thread(target=person)
        helper.start()
        try:
            return call()
        finally:
            helper.join()

    resume = ("resume", None)
    with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER) as run:
        live.command("instruct", "Sent before the pause.")
        pause()
        with pytest.raises(
            gw.SideEffectBlocked
        ):  # nobody can tell from outside that the agent hasn't read it
            held(tools.refund, resume)
        pause()
        assert held(tools.lookup, ("instruct", "Be quick."), resume) == "found"  # it changes nothing
        assert run.instructions() == ["Sent before the pause.", "Be quick."]

        pause("Arrived before the call.")
        with pytest.raises(gw.SideEffectBlocked):
            held(tools.refund, resume)
        pause("Read before the call.")
        assert run.instructions() == ["Arrived before the call.", "Read before the call."]
        assert held(tools.refund, resume) == "refunded"


def test_an_instruction_after_the_resume_leaves_the_held_call_alone(live: StubApi, tools: Tools) -> None:
    """Also if both arrive in one poll, before the held thread has woken up."""
    with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER) as run:
        for number in range(1, 4):
            live.command("pause")
            polled(live)

            def person(number: int = number) -> None:
                wait_for(lambda: len(of_type(live.events(), "control.paused")) >= number)
                live.command("resume")
                live.command("instruct", "Be friendlier.")

            helper = threading.Thread(target=person)
            helper.start()
            try:
                assert tools.refund() == "refunded"
            finally:
                helper.join()
            assert wait_for(lambda: run.instructions() == ["Be friendlier."])


def test_a_new_pause_holds_a_run_whose_last_pause_ran_out(live: StubApi, tools: Tools) -> None:
    def body() -> None:
        with gw.execution(controllable=True, max_pause_s=0.2, unreachable_s=FOREVER) as run:
            live.command("pause")
            polled(live)
            with pytest.raises(gw.SideEffectBlocked):
                tools.refund()
            run._control.max_pause_s = FOREVER
            live.command("pause")
            polled(live)
            tools.lookup()

    agent = Agent(body)
    assert seen(live, "control.paused", 2)
    time.sleep(0.1)
    assert tools.calls == []
    live.command("resume")
    agent.finish()
    assert gw.flush() is True
    assert control_events(live.events()) == ["paused", "pause_expired", "paused", "resumed"]


def test_a_pause_right_after_a_resume_goes_on_holding(live: StubApi, tools: Tools) -> None:
    def body() -> str:
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER):
            live.command("pause")
            polled(live)
            return tools.refund()

    agent = Agent(body)
    assert seen(live, "control.paused")
    live.command("resume")
    second = live.command("pause")
    assert seen(live, "control.resumed")
    time.sleep(0.1)
    # The held thread may have woken up between the two commands. Otherwise it is held for the new pause.
    if not tools.calls:
        assert seen(live, "control.paused", 2)
        assert of_type(live.events(), "control.paused")[1]["payload"]["intervention_id"] == second
        time.sleep(0.05)
        assert tools.calls == []
    live.command("resume")
    assert agent.finish() == "refunded"


def test_a_pause_of_a_run_that_is_held_already_is_confirmed(live: StubApi, tools: Tools) -> None:
    """Ghostwatch still showed the last pause as run out, so it let somebody pause again."""

    def body() -> None:
        with gw.execution(controllable=True, max_pause_s=FOREVER, unreachable_s=FOREVER):
            live.command("pause")
            polled(live)
            tools.refund()

    agent = Agent(body)
    assert seen(live, "control.paused")
    second = live.command("pause")
    assert seen(live, "control.paused", 2)
    assert of_type(live.events(), "control.paused")[1]["payload"] == {
        "intervention_id": second,
        "before": {"step_type": "tool_call", "name": "refund"},
    }
    assert tools.calls == []
    live.command("resume")
    agent.finish()


def test_an_unknown_command_is_skipped(live: StubApi, tools: Tools) -> None:
    with gw.execution(controllable=True) as run:
        live.command("take_control")  # from a newer server
        live.command("instruct", "Hello.")
        assert seen(live, "control.instruction_received")
        assert run.instructions() == ["Hello."]
        assert tools.refund() == "refunded"
