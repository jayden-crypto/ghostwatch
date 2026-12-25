"""Run the servers for the shared-run demo, on a database of their own.

    cd backend && uv run python -m scripts.share_stack     # Ctrl-C stops everything it started

It creates the `ghostwatch_demo` database if needed, migrates it, starts the API on port 8001 and the
share gateway on port 8002, and seeds demo history the first time. The dev database is never used.
Then, in another terminal, `cd demo && uv run python share_demo.py` starts a run that people can join.

The dashboard and the page behind the links are the frontend's and are started separately.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import sqlalchemy as sa

from app.config import REPO_ROOT, get_settings

API_PORT, GATEWAY_PORT = 8001, 8002
API_URL = f"http://127.0.0.1:{API_PORT}/api/v1"
FRONTEND_URL = "http://localhost:3001"  # the frontend in share-only mode, unless a tunnel is in front
DATABASE = "ghostwatch_demo"


def environment() -> dict[str, str]:
    settings = get_settings()
    url = sa.make_url(settings.database_url).set(database=DATABASE)
    return {
        **os.environ,
        "DATABASE_URL": url.render_as_string(hide_password=False),
        "GHOSTWATCH_API_KEY": settings.ghostwatch_api_key,
        "GHOSTWATCH_API_URL": API_URL,
        "SHARE_PUBLIC_ORIGIN": settings.share_public_origin or FRONTEND_URL,
        "LLM_PROVIDER": "rule_based",  # investigations here never call a paid API
    }


def create_database() -> None:
    url = sa.make_url(get_settings().database_url)
    with sa.create_engine(url, isolation_level="AUTOCOMMIT").connect() as connection:
        exists = sa.text("SELECT 1 FROM pg_database WHERE datname = :name")
        if not connection.scalar(exists, {"name": DATABASE}):
            connection.execute(sa.text(f"CREATE DATABASE {DATABASE}"))


def is_listening(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def wait_until_listening(port: int, server: subprocess.Popen) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and server.poll() is None:
        if is_listening(port):
            return
        time.sleep(0.1)
    raise SystemExit(f"The server for port {port} did not start; its messages are above.")


def stop(*_: object) -> None:
    """Ctrl-C arrives twice, from the terminal and from `uv run`: the second must not disturb the cleanup."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt


def main() -> None:
    env = environment()
    for port in (API_PORT, GATEWAY_PORT):
        if is_listening(port):
            raise SystemExit(f"Port {port} is already in use. Stop what is running there first.")
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    backend, python = REPO_ROOT / "backend", [sys.executable, "-m"]
    servers: list[subprocess.Popen] = []
    try:
        create_database()
        subprocess.run([*python, "alembic", "upgrade", "head"], cwd=backend, env=env, check=True)
        for app, port in (("app.main:app", API_PORT), ("app.share_gateway:app", GATEWAY_PORT)):
            options = ["--port", str(port), "--timeout-graceful-shutdown", "3", "--log-level", "warning"]
            servers.append(subprocess.Popen([*python, "uvicorn", app, *options], cwd=backend, env=env))
            wait_until_listening(port, servers[-1])
        with urllib.request.urlopen(f"{API_URL}/executions?limit=1", timeout=10) as response:
            empty = json.loads(response.read())["total"] == 0
        if empty:
            print("Seeding demo history:")
            subprocess.run(
                ["uv", "run", "python", "seed.py", "--all"], cwd=REPO_ROOT / "demo", env=env, check=True
            )
        print(f"\nAPI           : {API_URL}\nShare gateway : http://127.0.0.1:{GATEWAY_PORT}/api/v1/share")
        print("Next          : cd demo && uv run python share_demo.py\nCtrl-C stops both servers.")
        while all(server.poll() is None for server in servers):
            time.sleep(0.5)
        raise SystemExit("One of the servers stopped; its messages are above.")
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        for server in servers:
            server.terminate()
        for server in servers:
            server.wait(10)


if __name__ == "__main__":
    main()
