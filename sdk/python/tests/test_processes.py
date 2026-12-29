"""An agent that starts processes of its own. Each test runs one in a fresh interpreter, because forking pytest
itself would copy its threads and its stub server."""

from __future__ import annotations

import multiprocessing
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from conftest import API_KEY, StubApi

forks = pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="this system can't fork"
)

HEAD = """
import logging, multiprocessing, sys, time
import ghostwatch as gw
from ghostwatch import control

logging.basicConfig(format="LOG %(message)s", stream=sys.stdout)
control.POLL_INTERVAL = 0.02

@gw.tool
def pay(what):
    print("PAID", what, flush=True)

def in_child(function, *args, method="fork"):
    process = multiprocessing.get_context(method).Process(target=function, args=args)
    process.start()
    return process

def finish(process):
    process.join(20)
    print("CHILD", "hangs" if process.is_alive() else process.exitcode, flush=True)
    process.kill()

def init(**options):
    gw.init(agent=gw.Agent(slug="forker", name="Forker"), **options)
"""


def run_agent(api: StubApi, folder: Path, body: str) -> list[str]:
    """Run it as a script of its own. Returns the lines it printed."""
    script = folder / "agent.py"
    script.write_text(
        HEAD + textwrap.dedent(body) + "\nif __name__ == '__main__':\n    main()\n", encoding="utf-8"
    )
    done = subprocess.run(
        [sys.executable, "-W", "ignore", str(script)],
        env={**os.environ, "GHOSTWATCH_API_URL": api.url, "GHOSTWATCH_API_KEY": API_KEY},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def inputs(api: StubApi) -> list[str]:
    """What the recorded steps were called with, in the order in which they arrived."""
    return [event["payload"]["input"]["what"] for event in api.events() if event["type"] == "step.started"]


@forks
def test_a_forked_child_records_its_own_run_and_only_that(api: StubApi, tmp_path: Path) -> None:
    printed = run_agent(
        api,
        tmp_path,
        """
        def child():
            with gw.execution(input="child"):
                pay("in the child")
            print("SENT", gw.flush(3), flush=True)

        def main():
            init(flush_interval=60)
            with gw.execution(input="parent"):
                pay("in the parent")
                sender = gw._sdk.transport
                with sender._drain_lock, sender._buffer_lock:  # the sender is at work when the child is made
                    process = in_child(child)
                finish(process)
            gw.flush()
        """,
    )
    assert printed == ["PAID in the parent", "PAID in the child", "SENT True", "CHILD 0"]
    # Which of the two sends first is open.
    assert sorted(created["input"] for created in api.posts("/executions")) == ["child", "parent"]
    assert sorted(inputs(api)) == ["in the child", "in the parent"]


@pytest.mark.parametrize(
    ("method", "who_starts_the_sdk"),
    [("fork", "parent"), ("fork", "child"), ("spawn", "child"), ("forkserver", "child")],
)
def test_a_child_sends_its_run_before_it_ends(
    api: StubApi, tmp_path: Path, method: str, who_starts_the_sdk: str
) -> None:
    """`multiprocessing` ends most of its children without the functions that `atexit` keeps."""
    if method not in multiprocessing.get_all_start_methods():
        pytest.skip(f"this system has no {method}")
    printed = run_agent(
        api,
        tmp_path,
        f"""
        def child(who_starts_the_sdk):
            if who_starts_the_sdk == "child":
                init(flush_interval=60)
            with gw.execution(input="child"):
                pay("in the child")

        def main():
            if {who_starts_the_sdk!r} == "parent":
                init(flush_interval=60)
            finish(in_child(child, {who_starts_the_sdk!r}, method={method!r}))
        """,
    )
    assert printed == ["PAID in the child", "CHILD 0"]
    assert [created["input"] for created in api.posts("/executions")] == ["child"]
    assert api.events()[-1]["type"] == "execution.completed"


@forks
def test_a_forked_child_does_not_write_into_its_parents_run(api: StubApi, tmp_path: Path) -> None:
    printed = run_agent(
        api,
        tmp_path,
        """
        def child():
            pay("in the child")
            pay("in the child again")
            gw.flush()

        def main():
            init()
            with gw.execution() as run:
                with run._lock:  # another thread is recording a step when the child is made
                    process = in_child(child)
                finish(process)
                pay("in the parent")
            gw.flush()
        """,
    )
    assert [line for line in printed if not line.startswith("LOG")] == [
        "PAID in the child",
        "PAID in the child again",
        "CHILD 0",
        "PAID in the parent",
    ]
    (warning,) = [line for line in printed if line.startswith("LOG")]
    assert "forked" in warning
    assert inputs(api) == ["in the parent"]
    assert [event["seq"] for event in api.events()] == [1, 2, 3]


@forks
def test_a_pause_holds_a_forked_child_too(api: StubApi, tmp_path: Path) -> None:
    api.command("pause")
    printed = run_agent(
        api,
        tmp_path,
        """
        def child():
            time.sleep(0.3)  # long enough to hear of the pause
            try:
                pay("in the child")
            except gw.SideEffectBlocked as blocked:
                print("BLOCKED", blocked.reason, flush=True)

        def main():
            control.POLL_INTERVAL = 60  # the parent hears nothing
            init(flush_interval=0.02)
            with gw.execution(controllable=True, max_pause_s=0.5) as run:
                gw.flush()
                control.POLL_INTERVAL = 0.02
                with run._control._changed, run._control._stop._cond:  # the parent is polling at this moment
                    process = in_child(child)
                finish(process)
        """,
    )
    assert [line for line in printed if not line.startswith("LOG")] == ["BLOCKED max_pause", "CHILD 0"]


@forks
def test_a_forked_child_does_not_wait_for_the_parents_tls(api: StubApi, tmp_path: Path) -> None:
    """If the parent was setting up TLS when the child was made, a lock inside OpenSSL is held there for good."""
    printed = run_agent(
        api,
        tmp_path,
        """
        import urllib.request

        def set_up_tls(*args, **kwargs):
            time.sleep(60)

        def child():
            with gw.execution(input="child"):
                pay("in the child")
            print("SENT", gw.flush(3), flush=True)

        def main():
            init()
            urllib.request.HTTPSHandler.__init__ = set_up_tls
            finish(in_child(child))
        """,
    )
    assert printed == ["PAID in the child", "SENT True", "CHILD 0"]
    assert inputs(api) == ["in the child"]


@forks
def test_the_threads_of_a_forked_child_belong_to_its_own_run(api: StubApi, tmp_path: Path) -> None:
    printed = run_agent(
        api,
        tmp_path,
        """
        import threading

        def child():
            with gw.execution(input="child"):
                thread = threading.Thread(target=pay, args=["in a thread of the child"])
                thread.start()
                thread.join()
            gw.flush()

        def main():
            init()
            with gw.execution(input="parent"):
                finish(in_child(child))
            gw.flush()
        """,
    )
    assert printed == ["PAID in a thread of the child", "CHILD 0"]
    assert inputs(api) == ["in a thread of the child"]


def test_the_first_lookup_of_an_address_is_done_before_anything_can_fork(
    api: StubApi, tmp_path: Path
) -> None:
    """A fork in the middle of it left the child with half a codec, or a lock that is never released."""
    printed = run_agent(
        api,
        tmp_path,
        """
        import socket, threading
        look_up = socket.getaddrinfo
        threads = []

        def noted(*args, **options):
            threads.append(threading.current_thread().name)
            return look_up(*args, **options)

        def main():
            socket.getaddrinfo = noted
            init()
            with gw.execution():
                pass
            gw.flush()
            print(threads[0], threads[1])
        """,
    )
    assert printed == ["MainThread ghostwatch-flush"]


@pytest.mark.parametrize("method", multiprocessing.get_all_start_methods())
def test_the_sandbox_covers_processes_the_agent_starts(api: StubApi, tmp_path: Path, method: str) -> None:
    printed = run_agent(
        api,
        tmp_path,
        f"""
        from ghostwatch.replay import ReplaySession, replaying

        CLAIM = {{
            "replay": {{"id": "rpl_1", "mode": "sandbox", "side_effects_authorized": False}},
            "bundle": {{"original_execution": {{"id": "exe_1", "input": None}}, "recorded_calls": []}},
        }}

        def child():
            try:
                pay("in the child")
            except gw.SandboxRecordingMissing:
                print("BLOCKED", flush=True)

        def main():
            init()
            finish(in_child(child, method="{method}"))  # a "forkserver" starts here, before the replay
            with replaying(ReplaySession(CLAIM)), gw.execution():
                finish(in_child(child, method="{method}"))
            finish(in_child(child, method="{method}"))
            gw.flush()
            pay("after the replay")
        """,
    )
    assert [line for line in printed if not line.startswith("LOG")] == [
        "PAID in the child",
        "CHILD 0",
        "BLOCKED",
        "CHILD 0",
        "PAID in the child",
        "CHILD 0",
        "PAID after the replay",
    ]


@pytest.mark.parametrize("method", multiprocessing.get_all_start_methods())
def test_a_child_after_the_replay_is_not_in_the_sandbox(api: StubApi, tmp_path: Path, method: str) -> None:
    """Also if the replay was the first to start one, so that a "forkserver" was born inside the sandbox."""
    printed = run_agent(
        api,
        tmp_path,
        f"""
        from ghostwatch.replay import ReplaySession, replaying

        def claim(mode):
            return {{
                "replay": {{"id": "rpl_1", "mode": mode, "side_effects_authorized": mode == "live"}},
                "bundle": {{"original_execution": {{"id": "exe_1", "input": None}}, "recorded_calls": []}},
            }}

        def child(when):
            try:
                pay(when)
            except gw.SandboxRecordingMissing:
                print("BLOCKED", when, flush=True)

        def main():
            init()
            for mode in ("sandbox", "live"):
                with replaying(ReplaySession(claim(mode))):
                    in_child(child, mode, method="{method}").join(20)
            in_child(child, "afterwards", method="{method}").join(20)
        """,
    )
    assert [line for line in printed if not line.startswith("LOG")] == [
        "BLOCKED sandbox",
        "PAID live",
        "PAID afterwards",
    ]


@forks
def test_a_forked_child_can_replay_while_another_thread_of_the_parent_starts_one(
    api: StubApi, tmp_path: Path
) -> None:
    printed = run_agent(
        api,
        tmp_path,
        """
        from ghostwatch import replay

        def child():
            with replay.replaying(replay.ReplaySession({
                "replay": {"id": "rpl_1", "mode": "sandbox", "side_effects_authorized": False},
                "bundle": {"original_execution": {"id": "exe_1", "input": {}}, "recorded_calls": []},
            })):
                try:
                    pay("in the child")
                except gw.SandboxRecordingMissing:
                    print("BLOCKED", flush=True)

        def main():
            init()
            with replay._lock:  # what another thread holds at that moment
                process = in_child(child)
            finish(process)
        """,
    )
    assert printed == ["BLOCKED", "CHILD 0"]


@pytest.mark.parametrize("method", multiprocessing.get_all_start_methods())
def test_what_counts_for_a_process_is_when_it_starts_not_when_it_was_built(
    api: StubApi, tmp_path: Path, method: str
) -> None:
    printed = run_agent(
        api,
        tmp_path,
        f"""
        from ghostwatch.replay import ReplaySession, replaying

        def session():
            return ReplaySession({{
                "replay": {{"id": "rpl_1", "mode": "sandbox", "side_effects_authorized": False}},
                "bundle": {{"original_execution": {{"id": "exe_1", "input": None}}, "recorded_calls": []}},
            }})

        def child(when):
            try:
                pay(when)
            except gw.SandboxRecordingMissing:
                print("BLOCKED", when, flush=True)

        def build(when):
            return multiprocessing.get_context("{method}").Process(target=child, args=(when,))

        def run(process):
            process.start()
            process.join(20)

        def main():
            init()
            run(build("without a replay"))  # a "forkserver" starts here
            before = build("built before the first replay")
            with replaying(session()):
                run(before)
                during = build("built in a replay, started after it")
            run(during)
            between = build("built between two replays")
            with replaying(session()):
                run(between)
            run(build("after both"))
        """,
    )
    assert [line for line in printed if not line.startswith("LOG")] == [
        "PAID without a replay",
        "BLOCKED built before the first replay",
        "PAID built in a replay, started after it",
        "BLOCKED built between two replays",
        "PAID after both",
    ]
