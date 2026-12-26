"""A real language model on this computer, asked through Ollama (https://ollama.com).

Nothing leaves the computer and nothing costs money. Ollama can also pass a request on to its cloud
models through the same local address, so a model that does not run here is refused.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

URL = "http://127.0.0.1:11434"
SEED = 7
CONTEXT_TOKENS = 8192
MAX_ANSWER_TOKENS = 400
TEMPLATE_TOKENS = 200  # room for what Ollama adds around the messages

# Never through a proxy, not even one configured for the whole computer.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ModelUnavailable(Exception):
    """The model could not be asked, or it did not answer."""


@dataclass(frozen=True)
class Answer:
    text: str
    complete: bool  # False when the answer was cut off at MAX_ANSWER_TOKENS
    tokens_input: int | None  # as Ollama counted them; None if it did not say
    tokens_output: int | None


class LocalModel:
    def __init__(self, name: str, *, url: str = URL, timeout: float = 60.0) -> None:
        self.name = name if ":" in name else f"{name}:latest"  # what Ollama itself calls it
        self.url = url
        self.timeout = timeout

    def load(self) -> None:
        """Check that the model is installed and runs on this computer, then load it into memory."""
        installed = {entry["name"]: entry for entry in self._call("/api/tags")["models"]}
        entry = installed.get(self.name)
        if entry is None:
            raise ModelUnavailable(
                f"Ollama has no model {self.name} (it has: {', '.join(installed) or 'none'})"
            )
        if entry.get("remote_host") or entry.get("remote_model"):
            raise ModelUnavailable(f"{self.name} runs in Ollama's cloud and not on this computer")
        self._chat([])

    def ask(self, system: str, user: str, schema: dict[str, Any]) -> Answer:
        """The model's answer as text. Ollama holds it to the JSON schema; checking it is up to the caller."""
        # A token covers at least one byte, so this many bytes always fit. Without the check Ollama
        # would silently drop the start of a prompt that is too long, instructions included.
        size = len(system.encode()) + len(user.encode())
        if size > CONTEXT_TOKENS - MAX_ANSWER_TOKENS - TEMPLATE_TOKENS:
            raise ModelUnavailable(f"the prompt may be too long for the model ({size} bytes)")
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        reply = self._chat(messages, format=schema)
        return Answer(
            text=(reply.get("message") or {}).get("content") or "",
            complete=reply.get("done_reason") == "stop",
            tokens_input=reply.get("prompt_eval_count"),
            tokens_output=reply.get("eval_count"),
        )

    def _chat(self, messages: list[dict[str, str]], **extra: Any) -> dict[str, Any]:
        options = {
            "temperature": 0,
            "seed": SEED,
            "num_ctx": CONTEXT_TOKENS,
            "num_predict": MAX_ANSWER_TOKENS,
        }
        body = {"model": self.name, "messages": messages, "stream": False, "think": False, "options": options}
        return self._call("/api/chat", {**body, "keep_alive": "15m", **extra})

    def _call(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """GET, or POST if there is a body. Raises only ModelUnavailable."""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self.url + path, data=data, headers={"Content-Type": "application/json"}
        )
        try:
            with _opener.open(request, timeout=self.timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise ModelUnavailable(f"Ollama answered {exc.code}: {detail}") from None
        except (OSError, ValueError) as exc:
            raise ModelUnavailable(f"Ollama at {self.url} did not answer properly: {exc}") from None
