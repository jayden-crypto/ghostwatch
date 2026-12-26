"""Run everything the shared-run demo needs, on a database of its own.

    cd backend && uv run python -m scripts.share_stack                  # Ctrl-C stops everything it started
    cd backend && uv run python -m scripts.share_stack --tunnel         # the same, open to the internet
    cd backend && uv run python -m scripts.share_stack --backend-only   # without the frontend

It creates the `ghostwatch_demo` database if needed, migrates it and seeds demo history the first time. The dev
database is never used. Then it builds the frontend and starts four servers, all on this computer only:

    3000  the dashboard            8001  the API
    3001  the page behind links    8002  the share gateway

Then, in another terminal, `cd demo && uv run python share_demo.py` starts a run that people can join.

The frontend is built every time, because what it shows is fixed when it is built: an older build may be in mock
mode or read another API. The build replaces the one in `frontend/.next`, so run `npm run build` again before
using the dashboard with the dev API.

`--tunnel` puts port 3001, and nothing else, on the internet through Tailscale Funnel until this script stops. If
the script is killed outright (`kill -9`), it cannot close the tunnel: `tailscale funnel reset` does.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import sqlalchemy as sa

from app.config import REPO_ROOT, get_settings

API_PORT, GATEWAY_PORT = 8001, 8002
DASHBOARD_PORT, SHARE_PORT = 3000, 3001
API_URL = f"http://127.0.0.1:{API_PORT}/api/v1"
DASHBOARD_URL = f"http://localhost:{DASHBOARD_PORT}"
FRONTEND_URL = (
    f"http://localhost:{SHARE_PORT}"  # the frontend in share-only mode, unless a tunnel is in front
)
DATABASE = "ghostwatch_demo"
FRONTEND = REPO_ROOT / "frontend"
# What Node.js and npm need from the shell. None of these is a place for a password or a key.
FRONTEND_NEEDS = (
    *("PATH", "HOME", "TMPDIR", "LANG", "NODE_OPTIONS", "NODE_EXTRA_CA_CERTS", "NEXT_TELEMETRY_DISABLED"),
    *("SYSTEMROOT", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"),  # Windows
)


def environment(public_origin: str | None = None) -> dict[str, str]:
    """For the API, the gateway and the demo agent."""
    settings = get_settings()
    url = sa.make_url(settings.database_url).set(database=DATABASE)
    return {
        **os.environ,
        "DATABASE_URL": url.render_as_string(hide_password=False),
        "GHOSTWATCH_API_KEY": settings.ghostwatch_api_key,
        "GHOSTWATCH_API_URL": API_URL,
        "SHARE_PUBLIC_ORIGIN": public_origin or settings.share_public_origin or FRONTEND_URL,
        # The one in .env is for the dev API's dashboard. Both, because people type either address.
        "CORS_ORIGINS": f"{DASHBOARD_URL},http://127.0.0.1:{DASHBOARD_PORT}",
        "LLM_PROVIDER": "rule_based",  # investigations here never call a paid API
    }


def frontend_environment(public_origin: str) -> dict[str, str]:
    """For the frontend. Strangers can reach it through the tunnel, so it gets only what is named here."""
    return {
        **{name: os.environ[name] for name in FRONTEND_NEEDS if name in os.environ},
        "NEXT_PUBLIC_API_MODE": "live",
        "NEXT_PUBLIC_API_BASE_URL": API_URL,
        "SHARE_GATEWAY_URL": f"http://127.0.0.1:{GATEWAY_PORT}",
        "SHARE_PUBLIC_ORIGIN": public_origin,
    }


def create_database() -> None:
    url = sa.make_url(get_settings().database_url)
    try:
        with sa.create_engine(url, isolation_level="AUTOCOMMIT").connect() as connection:
            exists = sa.text("SELECT 1 FROM pg_database WHERE datname = :name")
            if not connection.scalar(exists, {"name": DATABASE}):
                connection.execute(sa.text(f"CREATE DATABASE {DATABASE}"))
    except sa.exc.OperationalError as error:
        raise SystemExit(
            f"Cannot connect to Postgres at {url.host}:{url.port}: {error.orig}\n"
            "If it is not running, start it with: docker compose up -d"
        ) from None


def is_listening(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def start(command: list[str], **options) -> subprocess.Popen:
    """In a process group of its own, which `end` needs. Ctrl-C then reaches only this script, which stops the rest."""
    return subprocess.Popen(command, start_new_session=True, **options)


def end(process: subprocess.Popen) -> None:
    """Stop a program and whatever it started.

    `uv`, `npm` and, on macOS, `tailscale` only start the real program. Stopping just them would leave that one
    running: for Tailscale, with the tunnel still open.
    """
    if sys.platform == "win32":  # no process groups; there, Ctrl-C reaches every program by itself
        process.terminate()
        process.wait(10)
        return
    deadline = time.monotonic() + 10
    with contextlib.suppress(ProcessLookupError, PermissionError):  # nothing of the group is left
        os.killpg(process.pid, signal.SIGTERM)
        while time.monotonic() < deadline:
            process.poll()  # an ended program counts as part of the group until its exit code is read
            os.killpg(process.pid, 0)
            time.sleep(0.05)
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def run(what: str, command: list[str], *, quiet: bool = False, **options) -> None:
    """Run a command to its end. A quiet one shows its messages only if it fails."""
    if quiet:
        print(f"{what} ...", flush=True)
        options |= {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    process = start(command, **options)
    try:
        output, _ = process.communicate()
    finally:
        end(process)
    if process.returncode != 0:
        print((output or b"").decode("utf-8", "replace"))
        raise SystemExit(f"{what} failed; the messages are above.")


def wait_until_listening(port: int, server: subprocess.Popen) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and server.poll() is None:
        if is_listening(port):
            return
        time.sleep(0.1)
    raise SystemExit(f"The server for port {port} did not start; its messages are above.")


def program(name: str, needed_for: str) -> str:
    if path := shutil.which(name):
        return path
    raise SystemExit(f"`{name}` is not installed or not on the PATH. It is needed for {needed_for}.")


def build_frontend(npm: str, env: dict[str, str]) -> None:
    if not (FRONTEND / "node_modules" / ".package-lock.json").is_file():  # npm writes it when it is done
        install = [npm, "ci", "--prefer-offline", "--no-audit", "--no-fund"]
        run("Installing the frontend's packages", install, quiet=True, cwd=FRONTEND, env=env)
    run("Building the frontend", [npm, "run", "build"], quiet=True, cwd=FRONTEND, env=env)


def tunnel_origin(tailscale: str) -> str:
    """The public address Tailscale Funnel gives this computer."""
    answer = subprocess.run([tailscale, "status", "--json"], capture_output=True)
    status = json.loads(answer.stdout) if answer.returncode == 0 else {}
    name = (status.get("Self") or {}).get("DNSName", "").rstrip(".")
    if status.get("BackendState") != "Running" or not name:
        raise SystemExit("Tailscale is not connected. Turn it on, turn any other VPN off, and try again.")
    return f"https://{name}"


def warn_if_still_open(tailscale: str) -> None:
    for _ in range(10):  # it may need a moment to close
        answer = subprocess.run([tailscale, "funnel", "status", "--json"], capture_output=True)
        if answer.returncode == 0 and answer.stdout.strip() == b"{}":  # nothing is served at all
            return
        time.sleep(0.5)
    print(
        "\nWARNING: the tunnel may still be open. Look: tailscale funnel status. Close: tailscale funnel reset."
    )


STOP_SIGNALS = [signal.SIGINT, signal.SIGTERM]
if hasattr(signal, "SIGHUP") and signal.getsignal(signal.SIGHUP) == signal.SIG_DFL:  # ignored under `nohup`
    STOP_SIGNALS.append(signal.SIGHUP)  # the terminal window was closed


def stop(*_: object) -> None:
    """Ctrl-C arrives twice, from the terminal and from `uv run`: the second must not disturb the cleanup."""
    for number in STOP_SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    raise KeyboardInterrupt


def main() -> None:
    parser = argparse.ArgumentParser(description="Run everything the shared-run demo needs.")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument(
        "--backend-only", action="store_true", help="only the database, the API and the gateway"
    )
    choice.add_argument(
        "--tunnel", action="store_true", help="open the share page to the internet (Tailscale Funnel)"
    )
    options = parser.parse_args()

    # Everything that can be missing is checked first, before anything is started.
    frontend_ports = () if options.backend_only else (DASHBOARD_PORT, SHARE_PORT)
    for port in (API_PORT, GATEWAY_PORT, *frontend_ports):
        if is_listening(port):
            raise SystemExit(f"Port {port} is already in use. Stop what is running there first.")
    if not options.backend_only:
        node, npm = program("node", "the frontend"), program("npm", "the frontend")
    tailscale = program("tailscale", "--tunnel") if options.tunnel else ""
    env = environment(tunnel_origin(tailscale) if options.tunnel else None)
    origin = env["SHARE_PUBLIC_ORIGIN"]
    for number in STOP_SIGNALS:
        signal.signal(number, stop)

    backend, python = REPO_ROOT / "backend", [sys.executable, "-m"]
    servers: dict[str, subprocess.Popen] = {}

    def serve(name: str, port: int, command: list[str], **where) -> None:
        servers[name] = start(command, **where)
        wait_until_listening(port, servers[name])

    try:
        create_database()
        run("The database migration", [*python, "alembic", "upgrade", "head"], cwd=backend, env=env)
        web = {"cwd": FRONTEND, "env": frontend_environment(origin), "stdout": subprocess.DEVNULL}
        if not options.backend_only:
            build_frontend(npm, web["env"])

        flags = ["--timeout-graceful-shutdown", "3", "--log-level", "warning", "--port"]
        uvicorn = [*python, "uvicorn", *flags]
        serve("API", API_PORT, [*uvicorn, str(API_PORT), "app.main:app"], cwd=backend, env=env)
        serve(
            "share gateway",
            GATEWAY_PORT,
            [*uvicorn, str(GATEWAY_PORT), "app.share_gateway:app"],
            cwd=backend,
            env=env,
        )
        with urllib.request.urlopen(f"{API_URL}/executions?limit=1", timeout=10) as response:
            empty = json.loads(response.read())["total"] == 0
        if empty:
            print("Seeding demo history:", flush=True)
            run("Seeding", ["uv", "run", "python", "seed.py", "--all"], cwd=REPO_ROOT / "demo", env=env)
        if not options.backend_only:
            next_start = [node, "node_modules/next/dist/bin/next", "start", "-H", "127.0.0.1", "-p"]
            serve("dashboard", DASHBOARD_PORT, [*next_start, str(DASHBOARD_PORT)], **web)
            serve("share page", SHARE_PORT, [node, "scripts/start-share.mjs", "-p", str(SHARE_PORT)], **web)

        print(f"\nAPI           : {API_URL}\nShare gateway : http://127.0.0.1:{GATEWAY_PORT}/api/v1/share")
        if not options.backend_only:
            print(f"Dashboard     : {DASHBOARD_URL}\nShare page    : {origin}/live")
        print("Next          : cd demo && uv run python share_demo.py\nCtrl-C stops everything.", flush=True)
        if options.tunnel:
            print(
                "\nOpening the share page to the internet. Tailscale says when it is available:", flush=True
            )
            servers["tunnel"] = start([tailscale, "funnel", str(SHARE_PORT)])
        while True:
            for name, server in servers.items():
                if server.poll() is not None:
                    raise SystemExit(f"The {name} stopped, so everything stops; its messages are above.")
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping.", flush=True)
    finally:
        for number in STOP_SIGNALS:  # nothing may cut the cleanup short
            signal.signal(number, signal.SIG_IGN)
        for server in reversed(servers.values()):  # the tunnel closes before the servers behind it
            end(server)
        if "tunnel" in servers:
            warn_if_still_open(tailscale)


if __name__ == "__main__":
    main()
