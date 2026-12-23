"""A Ghostwatch stand-in that runs as its own process, so a test can kill it and start it again.

    python stub_process.py <port> <state directory>

What the real server keeps in Postgres is kept in files here, so it survives a kill:
`events.jsonl` holds every event received, `polls.txt` a dot per poll for commands, and the test
writes the commands to `commands.json`.
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

EXECUTION_ID = "exe_" + "e" * 32


def main(port: int, state: Path) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            after = int(self.path.rsplit("after_ordinal=", 1)[1])
            commands = json.loads((state / "commands.json").read_text(encoding="utf-8"))
            self._send(200, {"commands": [command for command in commands if command["ordinal"] > after]})
            with (state / "polls.txt").open("a", encoding="utf-8") as log:
                log.write(".")

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("/agents"):
                self._send(201, {"id": "agt_" + "a" * 32})
            elif self.path.endswith("/executions"):
                self._send(201, {"id": EXECUTION_ID})
            else:
                with (state / "events.jsonl").open("a", encoding="utf-8") as log:
                    log.writelines(json.dumps(event) + "\n" for event in body["events"])
                self._send(202, {"accepted": len(body["events"])})

        def _send(self, status: int, response: dict[str, Any]) -> None:
            payload = json.dumps(response).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main(int(sys.argv[1]), Path(sys.argv[2]))
