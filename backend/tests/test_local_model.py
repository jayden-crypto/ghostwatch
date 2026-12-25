"""The demo's client for a local model, against a fake Ollama."""

import importlib
import json
import socket
from collections.abc import Iterator
from types import ModuleType

import pytest

from app.config import REPO_ROOT
from tests.fake_ollama import FakeOllama, decision, fake_ollama

SCHEMA = {"type": "object"}


@pytest.fixture
def local_model(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "demo"))
    return importlib.import_module("local_model")


@pytest.fixture
def ollama() -> Iterator[FakeOllama]:
    with fake_ollama() as fake:
        yield fake


def test_it_asks_for_a_reproducible_answer_in_the_schema(local_model: ModuleType, ollama: FakeOllama) -> None:
    model = local_model.LocalModel("small:4b", url=ollama.url)
    model.load()
    assert ollama.loaded == ["small:4b"]
    answer = model.ask("be brief", json.dumps({"q": "é"}), SCHEMA)
    assert (answer.text, answer.complete) == (decision("refund"), True)
    assert (answer.tokens_input, answer.tokens_output) == (321, 45)

    [sent] = ollama.chats
    assert (sent["model"], sent["stream"], sent["think"], sent["format"]) == (
        "small:4b",
        False,
        False,
        SCHEMA,
    )
    assert sent["options"]["temperature"] == 0
    assert isinstance(sent["options"]["seed"], int)
    assert [message["role"] for message in sent["messages"]] == ["system", "user"]


@pytest.mark.parametrize(
    ("name", "why"),
    [("missing", "no model missing:latest"), ("big:cloud", "runs in Ollama's cloud")],
)
def test_only_a_model_on_this_computer_is_used(
    local_model: ModuleType, ollama: FakeOllama, name: str, why: str
) -> None:
    with pytest.raises(local_model.ModelUnavailable, match=why):
        local_model.LocalModel(name, url=ollama.url).load()
    assert ollama.loaded == ollama.chats == []


def test_every_way_of_not_answering_is_the_same_error(local_model: ModuleType, ollama: FakeOllama) -> None:
    model = local_model.LocalModel("small:4b", url=ollama.url)
    ollama.answer = lambda facts: (500, {"error": "out of memory"})
    with pytest.raises(local_model.ModelUnavailable, match="500.*out of memory"):
        model.ask("system", "{}", SCHEMA)

    with socket.socket() as probe:  # a port nobody listens on
        probe.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{probe.getsockname()[1]}"
    with pytest.raises(local_model.ModelUnavailable, match="did not answer"):
        local_model.LocalModel("small:4b", url=dead).load()


def test_a_prompt_that_might_be_cut_is_not_sent(local_model: ModuleType, ollama: FakeOllama) -> None:
    model = local_model.LocalModel("small:4b", url=ollama.url)
    with pytest.raises(local_model.ModelUnavailable, match="too long"):
        model.ask("system", json.dumps("é" * 4000, ensure_ascii=False), SCHEMA)  # 8000 bytes
    assert ollama.chats == []


def test_an_answer_cut_off_by_the_token_limit_is_marked(local_model: ModuleType, ollama: FakeOllama) -> None:
    cut = {"message": {"role": "assistant", "content": '{"reason": "beca'}, "done_reason": "length"}
    ollama.answer = lambda facts: (200, cut)
    answer = local_model.LocalModel("small:4b", url=ollama.url).ask("system", "{}", SCHEMA)
    assert (answer.complete, answer.tokens_input, answer.tokens_output) == (False, None, None)
