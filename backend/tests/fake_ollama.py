"""An Ollama server for tests: the two endpoints the demo uses, with answers the test decides."""

import contextlib
import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCAL = {"name": "small:4b", "model": "small:4b"}
CLOUD = {
    "name": "big:cloud",
    "model": "big:cloud",
    "remote_model": "big",
    "remote_host": "https://ollama.com",
}


def decision(action: str, reason: str = "because", reply: str = "Dear customer") -> str:
    return json.dumps({"reason": reason, "action": action, "reply": reply})


class FakeOllama:
    """`answer` gets the user's prompt, read back from JSON, and returns the model's text.

    It can also return (status, body) to send that as it is.
    """

    def __init__(self) -> None:
        self.url = ""
        self.chats: list[dict] = []  # every request to /api/chat that had messages
        self.loaded: list[str] = []
        self.answer: Callable[[dict], str | tuple[int, dict]] = lambda facts: decision("refund")

    def respond(self, path: str, body: dict | None) -> tuple[int, dict]:
        if path == "/api/tags":
            return 200, {"models": [LOCAL, CLOUD]}
        assert path == "/api/chat" and body is not None
        if not body["messages"]:
            self.loaded.append(body["model"])
            return 200, {
                "model": body["model"],
                "message": {"role": "assistant", "content": ""},
                "done": True,
            }
        self.chats.append(body)
        answer = self.answer(json.loads(body["messages"][-1]["content"]))
        if isinstance(answer, tuple):
            return answer
        return 200, {
            "model": body["model"],
            "message": {"role": "assistant", "content": answer},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 321,
            "eval_count": 45,
        }


@contextlib.contextmanager
def fake_ollama() -> Iterator[FakeOllama]:
    fake = FakeOllama()

    class Handler(BaseHTTPRequestHandler):
        def _respond(self, body: dict | None) -> None:
            status, reply = fake.respond(self.path, body)
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self._respond(None)

        def do_POST(self) -> None:
            self._respond(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
