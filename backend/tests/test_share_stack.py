"""scripts/share_stack.py: what must hold because `--tunnel` puts one of its servers on the internet."""

import os
import subprocess
import sys
import time

import pytest

from scripts.share_stack import end, environment, frontend_environment, start


def is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX only")
def test_stopping_a_wrapper_also_stops_the_program_it_started():
    """`tailscale` on macOS is a shell script like this one; the program it leaves behind keeps the tunnel open."""
    program = f"{sys.executable} -c 'import os, time; print(os.getpid(), flush=True); time.sleep(60)'"
    wrapper = start(["/bin/sh", "-c", f"{program}\ntrue"], stdout=subprocess.PIPE)
    with wrapper.stdout as output:
        pid = int(output.readline())
    assert pid != wrapper.pid and is_running(pid)

    end(wrapper)

    deadline = time.monotonic() + 5
    while is_running(pid) and time.monotonic() < deadline:  # init collects the orphan
        time.sleep(0.05)
    assert not is_running(pid)


def test_the_frontend_gets_no_secrets(monkeypatch):
    """Not even one this script has never heard of."""
    for name in (
        "DATABASE_URL",
        "GHOSTWATCH_API_KEY",
        "TEST_DATABASE_URL",
        "NODE_AUTH_TOKEN",
        "SOMETHING_NEW",
    ):
        monkeypatch.setenv(name, "secret")
    env = frontend_environment("https://demo.example")
    assert "secret" not in env.values()
    assert env["PATH"] == os.environ["PATH"]  # without it, node and npm find nothing
    assert env["SHARE_PUBLIC_ORIGIN"] == "https://demo.example"


@pytest.mark.parametrize("address", ["http://localhost:3000", "http://127.0.0.1:3000"])
def test_the_dashboard_can_read_the_api_from_either_address(address):
    assert address in environment()["CORS_ORIGINS"].split(",")
