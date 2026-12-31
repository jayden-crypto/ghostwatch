from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import io
import itertools
import logging
import re
import socket
import threading
import time
import urllib.error
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from email.message import Message
from enum import Enum
from pathlib import Path
from typing import Any

import pytest
from conftest import AGENT, API_KEY, StubApi, closed_port_url, stub_error, wait_for, wait_until_open

import ghostwatch as gw
from ghostwatch import client
from ghostwatch.execution import to_json

STEP_ID = re.compile(r"stp_[0-9a-f]{32}")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")


@gw.tool(side_effects=False)
def web_search(query: str, limit: int = 3) -> dict:
    return {"results": [f"{query}-{index}" for index in range(limit)]}


@gw.tool(side_effects=True, name="submit_invoice")
def submit(invoice: dict) -> dict:
    return {"submitted": invoice["id"]}


def types(events: list[dict]) -> list[str]:
    return [event["type"] for event in events]


def test_a_nested_run_becomes_the_contract_event_stream(sdk: StubApi) -> None:
    with gw.execution(
        input={"question": "q"}, config={"model": "m", "expected_steps": ["web_search"]}, tags=["t"]
    ) as run:
        wait_until_open(run)
        with run.step("plan", type="reasoning", input={"q": "q"}) as plan:
            plan.output = {"queries": ["q"]}
        with run.step("research", metadata={"phase": 1}) as research:
            results = web_search("q", limit=2)
            run.log("searched")
            with run.step("summarize", type="llm_call", model="fake-llm") as summarize:
                summarize.output = "summary"
                summarize.tokens_input, summarize.tokens_output = 120, 30
                summarize.metadata["cached"] = False
            research.output = len(results["results"])
        run.output = {"answer": "summary"}
    assert results == {"results": ["q-0", "q-1"]}
    assert sdk.events() == []  # nothing was sent yet: recording never waits for the network
    assert gw.flush() is True
    assert re.fullmatch(r"exe_[0-9a-f]{32}", run.id)

    assert sdk.posts("/agents") == [
        {
            "slug": "research-assistant",
            "name": "Research Assistant",
            "description": None,
            "framework": "custom",
            "metadata": {},
        }
    ]
    (created,) = sdk.posts("/executions")
    assert created["agent_id"] == "agt_" + "a" * 32
    assert (created["input"], created["tags"]) == ({"question": "q"}, ["t"])
    assert created["config"] == {"model": "m", "expected_steps": ["web_search"]}
    assert TIMESTAMP.fullmatch(created["started_at"])
    assert "replay_of" not in created and "replay_id" not in created

    events = sdk.events()
    assert [event["seq"] for event in events] == list(range(1, 11))
    assert all(TIMESTAMP.fullmatch(event["timestamp"]) for event in events)
    assert types(events) == [
        "step.started", "step.completed",  # plan
        "step.started",  # research
        "step.started", "step.completed",  # web_search
        "log",
        "step.started", "step.completed",  # summarize
        "step.completed",  # research
        "execution.completed",
    ]  # fmt: skip
    (
        plan_start,
        plan_end,
        research_start,
        search_start,
        search_end,
        log,
        llm_start,
        llm_end,
        research_end,
        done,
    ) = (event["payload"] for event in events)
    ids = {plan_start["step_id"], research_start["step_id"], search_start["step_id"], llm_start["step_id"]}
    assert len(ids) == 4 and all(STEP_ID.fullmatch(step_id) for step_id in ids)
    assert plan_start == {
        "step_id": plan_start["step_id"],
        "parent_step_id": None,
        "name": "plan",
        "step_type": "reasoning",
        "input": {"q": "q"},
        "tool_name": None,
        "model": None,
        "attempt": 1,
        "metadata": {},
    }
    assert plan_end == {
        "step_id": plan_start["step_id"],
        "output": {"queries": ["q"]},
        "tokens_input": None,
        "tokens_output": None,
        "metadata": {},
    }
    assert (research_start["parent_step_id"], research_start["step_type"], research_start["metadata"]) == (
        None,
        "custom",
        {"phase": 1},
    )
    assert search_start["parent_step_id"] == research_start["step_id"]
    assert (search_start["name"], search_start["step_type"], search_start["tool_name"]) == (
        "web_search",
        "tool_call",
        "web_search",
    )
    assert search_start["input"] == {"query": "q", "limit": 2}
    assert search_start["metadata"] == {"side_effects": False}
    assert search_end["output"] == {"results": ["q-0", "q-1"]}
    assert log == {"level": "info", "message": "searched", "step_id": research_start["step_id"]}
    assert (llm_start["parent_step_id"], llm_start["model"]) == (research_start["step_id"], "fake-llm")
    assert (llm_end["tokens_input"], llm_end["tokens_output"], llm_end["metadata"]) == (
        120,
        30,
        {"cached": False},
    )
    assert research_end["output"] == 2
    assert done == {"output": {"answer": "summary"}}


def test_exceptions_are_recorded_then_reraised_unchanged(sdk: StubApi) -> None:
    original = KeyError("results")
    with (
        pytest.raises(KeyError) as caught,
        gw.execution(input={}) as run,
        run.step("outer"),
        run.step("parse_results", type="reasoning") as inner,
    ):
        inner.output = {"partial": True}
        raise original
    assert caught.value is original
    gw.flush()

    events = sdk.events()
    assert types(events) == ["step.started", "step.started", "step.failed", "step.failed", "execution.failed"]
    inner_failed, outer_failed, execution_failed = (event["payload"] for event in events[2:])
    assert inner_failed["step_id"] == events[1]["payload"]["step_id"]
    assert outer_failed["step_id"] == events[0]["payload"]["step_id"]
    assert inner_failed["output"] == {"partial": True}
    for error in (inner_failed["error"], outer_failed["error"], execution_failed["error"]):
        assert (error["type"], error["message"]) == ("KeyError", "'results'")
        assert "Traceback (most recent call last)" in error["stacktrace"]
        assert "raise original" in error["stacktrace"]
    assert set(execution_failed) == {"error"}


def test_tool_calls_record_inputs_outputs_and_retry_attempts(sdk: StubApi) -> None:
    responses = iter([RuntimeError("429"), RuntimeError("429"), {"kb": "article"}, {"kb": "again"}])

    @gw.tool
    def retrieve_kb(topic: str) -> dict:
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    with gw.execution(input={}) as run:
        results = []
        for _ in range(3):
            try:
                results.append(retrieve_kb("billing"))
            except RuntimeError as exc:
                results.append(str(exc))
        results.append(retrieve_kb(topic="billing"))
        results.append(submit({"id": 17}))
        run.output = results
    assert results == ["429", "429", {"kb": "article"}, {"kb": "again"}, {"submitted": 17}]
    gw.flush()

    starts = [event["payload"] for event in sdk.events() if event["type"] == "step.started"]
    assert [(start["tool_name"], start["attempt"]) for start in starts] == [
        ("retrieve_kb", 1),
        ("retrieve_kb", 2),
        ("retrieve_kb", 3),
        ("retrieve_kb", 1),  # the previous call succeeded, so this is a fresh first attempt
        ("submit_invoice", 1),
    ]
    assert all(
        start["step_type"] == "tool_call" and start["input"] == {"topic": "billing"} for start in starts[:4]
    )
    assert starts[4]["input"] == {"invoice": {"id": 17}}
    assert starts[4]["metadata"] == {"side_effects": True}
    assert types(sdk.events())[1:6:2] == ["step.failed", "step.failed", "step.completed"]
    assert submit.__ghostwatch_tool__ == {"name": "submit_invoice", "side_effects": True}


def test_a_tool_called_with_bad_arguments_raises_the_normal_type_error(sdk: StubApi) -> None:
    with pytest.raises(TypeError, match="web_search"), gw.execution():
        web_search()  # type: ignore[call-arg]
    gw.flush()
    assert types(sdk.events()) == ["step.started", "step.failed", "execution.failed"]


def test_tools_run_normally_outside_an_execution(sdk: StubApi) -> None:
    assert web_search("x", 1) == {"results": ["x-0"]}
    assert gw.flush() is True
    assert sdk.requests == []


def test_unserialisable_values_never_break_the_agent(sdk: StubApi) -> None:
    class Opaque:
        def __repr__(self) -> str:
            return "<Opaque>"

    with gw.execution(input={"when": datetime(2026, 1, 1), 1: {"a", "b"}}) as run:
        with run.step("load") as step:
            step.output = {"blob": b"\x00\x01", "object": Opaque(), "items": (1, 2)}
        run.output = Opaque()
    assert gw.flush() is True
    (created,) = sdk.posts("/executions")
    assert created["input"]["when"] == repr(datetime(2026, 1, 1))
    assert sorted(created["input"]["1"]) == ["a", "b"]
    completed = sdk.events()[1]["payload"]
    assert completed["output"] == {"blob": repr(b"\x00\x01"), "object": "<Opaque>", "items": [1, 2]}
    assert sdk.events()[-1]["payload"] == {"output": "<Opaque>"}


def test_values_that_cannot_even_be_shown_never_break_the_agent(sdk: StubApi) -> None:
    class NoRepr:
        def __repr__(self) -> str:
            raise RuntimeError("no repr")

    class NoText(Exception):
        def __str__(self) -> str:
            raise RuntimeError("no text")

    tree: dict[str, Any] = {"name": "root"}
    tree["children"] = [{"name": "leaf", "parent": tree}]  # it contains itself
    deep: list[Any] = []
    for _ in range(100_000):
        deep = [deep]
    with pytest.raises(NoText), gw.execution(input={"tree": tree}) as run:
        with run.step("tree") as step:
            step.output = {"tree": tree, "size": 2}
        with run.step("deep") as step:
            step.output = {"deep": deep, "size": 1}
        with run.step("object") as step:
            step.output = NoRepr()
        raise NoText
    assert gw.flush() is True
    tree_output, deep_output, object_output = (
        event["payload"]["output"] for event in sdk.events() if event["type"] == "step.completed"
    )
    assert (tree_output["size"], tree_output["tree"]["name"]) == (2, "root")
    assert tree_output["tree"]["children"][0]["name"] == "leaf"
    if (
        "_truncated" not in deep_output
    ):  # from Python 3.14 on, JSON takes this many levels, and it is only too large
        assert deep_output["size"] == 1
    assert object_output == "<NoRepr that cannot be shown>"
    assert sdk.events()[-1]["payload"]["error"]["type"] == "NoText"


def test_a_value_of_the_wrong_kind_costs_neither_the_run_nor_others(
    sdk: StubApi, caplog: pytest.LogCaptureFixture
) -> None:
    """Ghostwatch refuses a whole batch over one of these, and what isn't JSON would stop the sender."""

    class Model(Enum):
        SMALL = "small-1"

    class Tokens:  # such as the integers of numpy
        def __index__(self) -> int:
            return 12

    class Unreadable(dict[str, Any]):
        def items(self) -> Any:
            raise RuntimeError("closed")

    with gw.execution(tags=["demo", 7]) as run:  # type: ignore[list-item]
        with run.step("", "llm_call", model=Model.SMALL, attempt=0) as step:  # type: ignore[arg-type]
            step.tokens_input, step.tokens_output = Tokens(), object()  # type: ignore[assignment]
        with run.step(404, "tool_call", tool_name=404) as step:  # type: ignore[arg-type]
            step.tokens_input, step.tokens_output = 7.0, -1  # type: ignore[assignment]
        with run.step("sum") as step:
            step.metadata = None  # type: ignore[assignment]
        with run.step("sum") as step:
            step.metadata = "checked"  # type: ignore[assignment]
        with run.step("sum") as step:
            step.metadata = Unreadable(rows=1)
        run.log(object())  # type: ignore[arg-type]
        for level in ("WARN", "critical", "loud"):
            run.log("hm", level=level)
    assert gw.flush() is True
    assert sdk.posts("/executions")[0]["tags"] == ["demo", "7"]
    first, first_end, second, second_end, _, third_end, _, fourth_end, _, fifth_end = (
        event["payload"] for event in sdk.events() if event["type"].startswith("step.")
    )
    assert (third_end["metadata"], fourth_end["metadata"]) == ({}, {"value": "checked"})
    assert fifth_end["metadata"] == {"value": "<Unreadable that cannot be shown>"}
    logs = [event["payload"]["level"] for event in sdk.events() if event["type"] == "log"]
    assert logs == ["info", "warning", "error", "info"]
    assert (first["name"], first["model"], first["attempt"]) == ("llm_call", "Model.SMALL", 1)
    assert (second["name"], second["tool_name"], second["attempt"]) == ("404", "404", 1)
    # An unknown number of tokens is null, never a guess.
    assert (first_end["tokens_input"], first_end["tokens_output"]) == (12, None)
    assert (second_end["tokens_input"], second_end["tokens_output"]) == (7, None)
    assert "attempt starts at 1" in caplog.text
    assert "tokens must be whole numbers" in caplog.text
    assert "a log level is one of" in caplog.text


def test_a_run_that_cannot_be_sent_does_not_hold_up_the_others(sdk: StubApi) -> None:
    with gw.execution() as broken:
        broken._emit("log", {"level": "info", "message": object(), "step_id": None})
    with gw.execution() as run:
        run.output = "fine"
    assert gw.flush() is False
    assert sdk.events()[-1]["payload"] == {"output": "fine"}


def test_what_the_agent_changes_afterwards_is_recorded_as_it_was(sdk: StubApi) -> None:
    """Most agents pass the same growing list of messages to every call of their model."""
    messages = [{"role": "user", "content": "hi"}]
    with gw.execution() as run:
        for _ in range(3):
            with run.step("think", type="llm_call", input={"messages": messages}) as step:
                step.output = {"seen": messages}
            messages.append({"role": "assistant", "content": "hello"})
    assert gw.flush() is True
    steps = [event["payload"] for event in sdk.events() if event["type"].startswith("step.")]
    assert [len(step["input"]["messages"]) for step in steps[::2]] == [1, 2, 3]
    assert [len(step["output"]["seen"]) for step in steps[1::2]] == [1, 2, 3]


def test_to_json() -> None:
    assert to_json({"a": [1, 2.5, None, True, "x"]}) == {"a": [1, 2.5, None, True, "x"]}
    assert to_json((1, {2})) == [1, [2]]
    assert to_json({1: object}) == {"1": repr(object)}
    assert to_json({"score": float("nan"), "limit": float("inf"), "ok": 1.5}) == {
        "score": "nan",
        "limit": "inf",
        "ok": 1.5,
    }


def test_to_json_shows_what_is_used_twice_twice() -> None:
    order = {"id": 7, "at": datetime(2026, 1, 1)}  # not JSON itself, so there is no plain copy of it
    copy = {"id": 7, "at": repr(datetime(2026, 1, 1))}
    assert to_json({"first": order, "last": order}) == {"first": copy, "last": copy}


def test_to_json_of_items_that_are_made_while_they_are_read() -> None:
    """Such an item is gone right after its copy, and a later one may get its id."""

    class Wrapped(dict[str, Any]):
        def items(self) -> Any:
            return ((key, Wrapped(item) if type(item) is dict else item) for key, item in super().items())

    at = datetime(2026, 1, 1)  # not JSON, so there is no plain copy
    orders = Wrapped({f"order{amount}": {"amount": amount, "at": at} for amount in range(8)})
    assert [order["amount"] for order in to_json(orders).values()] == list(range(8))


def test_to_json_is_quick_when_everything_points_at_everything() -> None:
    people: list[dict[str, Any]] = [{"name": f"p{index}"} for index in range(40)]
    for person in people:
        person["friends"] = people
    started = time.monotonic()
    copy = to_json(people[0])
    assert time.monotonic() - started < 2
    assert [friend["name"] for friend in copy["friends"][1:]] == [f"p{index}" for index in range(1, 40)]
    assert copy["friends"][0] == "<dict that contains this>"
    assert copy["friends"][1]["friends"] == "<list that contains this>"

    several: dict[str, Any] = {"shared": {"at": datetime(2026, 1, 1)}}
    several |= {"itself": several, "again": several["shared"]}
    assert to_json(several)["again"] == "<dict shown before>"


def test_invalid_step_type_is_a_programming_error(sdk: StubApi) -> None:
    with gw.execution() as run, pytest.raises(ValueError, match="step type"):
        run.step("x", type="thinking")


def test_fail_open_when_ghostwatch_is_unreachable(caplog: pytest.LogCaptureFixture) -> None:
    gw.init(
        agent=AGENT,
        api_url=closed_port_url(),
        api_key=API_KEY,
        flush_interval=0.05,
        batch_size=2,
        timeout=0.5,
    )
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="ghostwatch"), gw.execution(input={"q": 1}) as run:
        with run.step("plan") as step:
            step.output = 1
        answer = web_search("q", 1)
        run.output = answer
    elapsed = time.monotonic() - started
    assert answer == {"results": ["q-0"]}
    assert elapsed < 0.5, f"the agent was slowed down by {elapsed:.2f}s"
    with caplog.at_level(logging.WARNING, logger="ghostwatch"):
        assert gw.flush(timeout=1.0) is False
    assert any("unreachable" in record.message for record in caplog.records)
    assert run.id is None


class RawServer:
    """Answers every request with `answer(connection)`, however wrong that is."""

    def __init__(self, answer: Callable[[socket.socket], None]) -> None:
        self._answer = answer
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._listener.getsockname()[1]}/api/v1"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        with contextlib.suppress(OSError):  # closed
            while True:
                connection, _ = self._listener.accept()
                threading.Thread(target=self._one, args=(connection,), daemon=True).start()

    def _one(self, connection: socket.socket) -> None:
        with connection, contextlib.suppress(OSError):  # the SDK has hung up
            with connection.makefile("rb") as request:  # all of it, or closing would reset the connection
                length = 0
                while (line := request.readline().strip()) != b"":
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":")[1])
                request.read(length)
            self._answer(connection)

    def close(self) -> None:
        self._listener.close()


@pytest.fixture
def raw_server() -> Iterator[Callable[..., RawServer]]:
    servers: list[RawServer] = []

    def start(answer: Callable[[socket.socket], None]) -> RawServer:
        servers.append(RawServer(answer))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


@pytest.mark.parametrize("part", ["headers", "body"])
def test_a_flush_ends_in_time_however_slowly_the_server_answers(raw_server: Any, part: str) -> None:
    def dribble(connection: socket.socket) -> None:
        connection.sendall(b"HTTP/1.1 200 OK\r\n" + (b"" if part == "headers" else b"\r\n"))
        for _ in range(60):  # never a pause as long as the SDK's timeout, so that one never ends it
            time.sleep(0.05)
            connection.sendall(b"X")

    gw.init(agent=AGENT, api_url=raw_server(dribble).url, api_key=API_KEY, flush_interval=60, timeout=0.5)
    with gw.execution() as run:
        pass
    started = time.monotonic()
    assert gw.flush(timeout=0.3) is False
    assert time.monotonic() - started < 1
    assert run.id is None


def ok(body: bytes) -> bytes:
    return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body


@pytest.mark.parametrize(
    "answer",
    [ok(b"[1]"), ok(b"{}"), ok(b"<html>"), ok(b"\xff"), b"\x00\xff nonsense\r\n\r\n", ok(b"{}")[:-1]],
    ids=["a list", "no id", "a web page", "not text", "not HTTP", "cut off"],
)
def test_a_wrong_answer_is_one_warning_and_not_a_traceback(
    raw_server: Any, quick_retries: None, caplog: pytest.LogCaptureFixture, answer: bytes
) -> None:
    server = raw_server(lambda connection: connection.sendall(answer))
    gw.init(agent=AGENT, api_url=server.url, api_key=API_KEY, flush_interval=0.01, timeout=0.5)
    with caplog.at_level(logging.WARNING, logger="ghostwatch"):
        with gw.execution() as run:
            assert web_search("q", 1) == {"results": ["q-0"]}
        assert wait_for(lambda: gw._sdk.transport._states[0].failures > 3)
    assert len(caplog.records) == 1  # it says once that events will be retried
    assert all(f"wrong answer from {server.url}/agents" in record.message for record in caplog.records)
    assert all(record.exc_info is None for record in caplog.records)
    assert run.id is None


def test_an_endless_answer_is_not_read_to_its_end(
    raw_server: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(client, "MAX_ANSWER_BYTES", 100_000)
    sent = []

    def endless(connection: socket.socket) -> None:
        connection.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        while True:
            sent.append(connection.send(b" " * 65536))

    gw.init(agent=AGENT, api_url=raw_server(endless).url, api_key=API_KEY, flush_interval=60, timeout=2)
    with caplog.at_level(logging.WARNING, logger="ghostwatch"):
        with gw.execution():
            pass
        assert gw.flush(timeout=0.3) is False
    assert any("larger than" in record.message for record in caplog.records)
    assert sum(sent) < 50_000_000


def test_fail_open_when_ghostwatch_rejects_the_key(api: StubApi, caplog: pytest.LogCaptureFixture) -> None:
    gw.init(agent=AGENT, api_url=api.url, api_key="wrong-key", flush_interval=60, batch_size=10_000)
    with caplog.at_level(logging.WARNING, logger="ghostwatch"):
        with gw.execution() as run:
            assert web_search("q", 1) == {"results": ["q-0"]}
        assert gw.flush() is False  # the run was given up on
        assert gw.flush() is True  # which is said once, and nothing is retried forever
    assert api.requests == []
    assert any("HTTP 401" in record.message and "dropped" in record.message for record in caplog.records)
    assert run.id is None


def test_a_run_exists_before_its_first_event(sdk: StubApi) -> None:
    """One that hangs while it loads must be seen, too."""
    with gw.execution(input={"q": 1}) as run:
        wait_until_open(run)
        assert sdk.posts("/executions")[0]["input"] == {"q": 1}
        assert sdk.events() == []
    assert gw.flush() is True
    assert len(sdk.posts("/executions")) == 1


def test_a_refusal_does_not_keep_its_connection_open() -> None:
    refusal = urllib.error.HTTPError("http://x", 503, "Down", Message(), io.BytesIO(b"{}"))
    client._error_body(refusal)
    assert refusal.closed


def test_a_server_that_fails_now_and_then_does_not_cost_the_run(
    api: StubApi, quick_retries: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client, "MAX_EVENTS_PER_REQUEST", 1)
    respond, tries, all_waiting = api._respond, itertools.count(), threading.Event()

    def shaky(path: str, body: dict[str, Any], authorization: str | None) -> tuple[int, dict[str, Any]]:
        all_waiting.wait(5)
        if path.endswith("/events") and next(tries) % 2:
            return 503, stub_error(503)
        return respond(path, body, authorization)

    monkeypatch.setattr(api, "_respond", shaky)
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    with gw.execution() as run:
        for number in range(10):
            run.log(str(number))
    all_waiting.set()
    assert wait_for(lambda: gw._sdk.transport.pending_count() == 0)
    messages = [event["payload"]["message"] for event in api.events() if event["type"] == "log"]
    assert messages == [str(number) for number in range(10)]


def test_what_does_not_fit_is_counted_and_the_run_still_ends(
    sdk: StubApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client, "MAX_PENDING_PER_RUN", 4)
    with gw.execution() as run:
        wait_until_open(run)
        run.log("1")
        with run.step("whole"):
            pass
        with run.step("cut"):  # its start is the last event that fits
            with run.step("lost"):
                pass
            assert gw.flush() is False  # says that something is missing
            with run.step("after the outage"):
                pass
        run.output = "done"
    assert gw.flush() is True
    events = sdk.events()
    assert [(event["seq"], event["type"]) for event in events] == [
        (1, "log"),
        (2, "step.started"),
        (3, "step.completed"),
        (4, "step.started"),
        (5, "log"),  # in place of 5 and 6
        (7, "step.started"),
        (8, "step.completed"),
        (9, "step.completed"),
        (10, "execution.completed"),
    ]
    assert events[4]["payload"]["message"].startswith("2 event(s) from here on are missing")


def test_the_end_of_a_step_whose_start_is_missing_is_left_out(
    sdk: StubApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ghostwatch would refuse it, and the rest of the run with it."""
    monkeypatch.setattr(client, "MAX_PENDING_PER_RUN", 1)
    with gw.execution() as run:
        wait_until_open(run)
        run.log("1")
        with run.step("lost"):
            assert gw.flush() is False
        assert gw.flush() is False
    assert gw.flush() is True
    events = sdk.events()
    assert [(event["seq"], event["type"]) for event in events] == [
        (1, "log"),
        (2, "log"),
        (3, "log"),
        (4, "execution.completed"),
    ]
    assert all("1 event(s) from here on are missing" in e["payload"]["message"] for e in events[1:3])


def test_the_oldest_ended_run_makes_room(
    api: StubApi, quick_retries: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client, "MAX_PENDING", 7)
    api.outage = 503
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    for number in range(3):
        with gw.execution(input=number) as run:
            run.log("a")
            run.log("b")
    api.outage = None
    assert gw.flush() is False
    # The oldest one goes, unless it is being sent at that moment: then the next one does.
    kept = sorted(created["input"] for created in api.posts("/executions"))
    assert kept in ([1, 2], [0, 2])


def test_a_run_that_is_being_sent_does_not_make_room(
    api: StubApi, quick_retries: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropped right after it was created, it would be in Ghostwatch without an end, like a run that hangs."""
    monkeypatch.setattr(client, "MAX_PENDING", 7)
    being_created, go_on = threading.Event(), threading.Event()
    create = client.Transport._create_execution

    def slow_create(self: client.Transport, run: object, deadline: float | None) -> str:
        run_id = create(self, run, deadline)
        being_created.set()
        assert go_on.wait(5)
        return run_id

    monkeypatch.setattr(client.Transport, "_create_execution", slow_create)
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    for number in range(3):
        with gw.execution(input=number) as run:
            run.log("a")
            run.log("b")
        assert being_created.wait(5)
    go_on.set()
    assert gw.flush() is False
    assert [created["input"] for created in api.posts("/executions")] == [0, 2]
    ends = [event for event in api.events() if event["type"] == "execution.completed"]
    assert len(ends) == 2


def test_starting_the_sdk_again_for_every_job_costs_nothing(
    api: StubApi, quick_retries: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some programs do that. It must neither wait for Ghostwatch nor lose what is waiting to be sent."""
    api.outage = 503
    start = time.monotonic()
    for number in range(3):
        same = gw.Agent(AGENT.slug, AGENT.name, AGENT.description, AGENT.framework, dict(AGENT.metadata))
        gw.init(agent=same, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
        with gw.execution(input=number):
            pass
    assert time.monotonic() - start < 2
    api.outage = None
    assert gw.flush() is True
    assert [created["input"] for created in api.posts("/executions")] == [0, 1, 2]


@pytest.mark.parametrize("init_again", [True, False])
def test_runs_are_recorded_again_after_the_database_was_emptied(api: StubApi, init_again: bool) -> None:
    api.known_agents = set()
    for number in range(3):
        if init_again or number == 0:
            gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
        with gw.execution(input=number) as run:
            pass
        assert gw.flush() is True
        assert run.id is not None
        if number == 0:
            api.known_agents.clear()
    assert len(api.posts("/agents")) == 2


def test_a_run_that_stays_unknown_is_tried_only_once_more(api: StubApi) -> None:
    class Forgetful(set):
        def add(self, agent_id: str) -> None:
            pass

    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    with gw.execution():
        pass
    assert gw.flush() is True
    api.known_agents = Forgetful()
    with gw.execution() as run:
        pass
    assert gw.flush() is False
    assert run.id is None
    assert len(api.posts("/executions")) == 3  # one for the first run, two for the second


def test_threads_that_start_the_sdk_at_once_share_one_sender(
    api: StubApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one each, only the last one's events would be waited for when the program ends."""
    monkeypatch.setattr(client.NullTransport, "close", lambda self: time.sleep(0.05) or True)
    together, senders = threading.Barrier(4), []

    def work() -> None:
        together.wait(5)
        gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY)
        senders.append(gw._sdk.transport)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert len(senders) == 4 and len(set(senders)) == 1


def test_a_run_keeps_the_sender_it_started_with(
    api: StubApi, quick_retries: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two senders for one run may send its end first, and Ghostwatch then takes nothing more of it."""
    api.outage = 503  # so that nothing of the run has been sent when the second one comes
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    with gw.execution() as run:
        with run.step("before"):
            pass
        gw.init(agent=gw.Agent("another", "Another"), api_url=api.url, api_key=API_KEY, flush_interval=0.005)
        with run.step("after"):
            pass
    api.outage = None
    assert wait_for(lambda: len(api.events()) >= 5)
    assert gw.flush() is True
    assert [agent["slug"] for agent in api.posts("/agents")] == [AGENT.slug]
    assert len(api.posts("/executions")) == 1
    assert [event["seq"] for event in api.events()] == [1, 2, 3, 4, 5]


def test_flush_waits_for_what_was_recorded_before_the_settings_changed(
    api: StubApi, quick_retries: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.outage = 503
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    with gw.execution(input="before"):
        pass
    start = time.monotonic()
    gw.init(agent=gw.Agent("another", "Another"), api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    assert time.monotonic() - start < 1  # the agent doesn't wait for Ghostwatch
    assert gw.flush(timeout=0.2) is False
    api.outage = None
    assert gw.flush() is True
    assert [created["input"] for created in api.posts("/executions")] == ["before"]


def test_what_waits_when_the_settings_change_is_still_sent(
    api: StubApi, quick_retries: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.outage = 503
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    with gw.execution(input="before"):
        pass
    replaced = gw._sdk.transport
    gw.init(agent=gw.Agent("another", "Another"), api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    with gw.execution(input="after"):
        pass
    time.sleep(0.2)  # by now a sender that stops at once has stopped
    api.outage = None
    assert wait_for(lambda: replaced.pending_count() == 0 and gw._sdk.transport.pending_count() == 0)
    assert sorted(created["input"] for created in api.posts("/executions")) == ["after", "before"]
    assert wait_for(lambda: replaced._thread is None)


def test_an_outage_before_the_first_event_costs_nothing(api: StubApi, quick_retries: None) -> None:
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    api.outage = 503
    with gw.execution() as run:
        assert wait_for(lambda: gw._sdk.transport._states[0].failures > 5)
        api.outage = None
        with run.step("after loading"):
            pass
    assert gw.flush() is True
    assert [event["seq"] for event in api.events()] == [1, 2, 3]


def test_server_errors_are_retried_and_order_is_kept(sdk: StubApi) -> None:
    with gw.execution() as run:
        wait_until_open(run)
        sdk.fail_next(2, 503)
        for index in range(3):
            with run.step(f"step-{index}"):
                pass
    assert gw.flush(timeout=0.4) is False  # first attempt hits a 503
    assert gw.flush(timeout=0.4) is False  # so does the second
    assert sdk.events() == []
    assert gw.flush() is True
    assert [event["seq"] for event in sdk.events()] == list(range(1, 8))
    assert len(sdk.posts("/executions")) == 1  # the execution was created once, not once per attempt
    assert gw.flush() is True
    assert len(sdk.events()) == 7  # and nothing is sent twice


def test_a_run_is_started_again_with_the_same_key_if_the_answer_is_lost(sdk: StubApi) -> None:
    """Ghostwatch may have started it. Without the key, that run would stay open and later count as timed out."""
    sdk.lost_answers = 2
    with gw.execution():
        pass
    assert gw.flush() is True
    with gw.execution():
        pass
    assert gw.flush() is True
    lost, lost_too, answered, next_run = sdk.keys
    assert lost is not None and lost == lost_too == answered != next_run


def test_flush_tries_again_until_its_time_is_up(sdk: StubApi) -> None:
    """Otherwise a server that restarts just as the agent ends would never hear how the run ended."""
    with gw.execution() as run:
        with run.step("only"):
            pass
        wait_until_open(run)
        sdk.fail_next(2, 503)
    assert gw.flush(timeout=5) is True
    assert types(sdk.events()) == ["step.started", "step.completed", "execution.completed"]


def test_an_ordinary_run_is_not_given_up_on_during_a_flush(api: StubApi, quick_retries: None) -> None:
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.005)
    with gw.execution() as run:
        wait_until_open(run)
        api.outage = 503
    back = threading.Timer(0.5, lambda: setattr(api, "outage", None))  # time for some 20 tries
    back.start()
    assert gw.flush(timeout=5) is True
    back.join()
    assert types(api.events()) == ["execution.completed"]


def test_flush_ends_early_when_there_is_no_time_for_another_try(sdk: StubApi) -> None:
    with gw.execution():
        pass
    sdk.outage = 503
    started = time.monotonic()
    assert gw.flush(timeout=0.4) is False
    assert time.monotonic() - started < 0.4


def test_a_warning_says_which_address_did_not_take_the_events(
    api: StubApi, caplog: pytest.LogCaptureFixture
) -> None:
    def warnings(url: str) -> str:
        caplog.clear()
        gw.init(agent=AGENT, api_url=url, api_key=API_KEY, flush_interval=60, timeout=1)
        with caplog.at_level(logging.WARNING, logger="ghostwatch"):
            with gw.execution():
                pass
            gw.flush(timeout=0.3)
            assert wait_for(lambda: caplog.records)  # the request may take longer than the flush waited
        return " ".join(record.message for record in caplog.records)

    nobody = "http://127.0.0.1:9/api/v1"
    assert f"unreachable at {nobody}/agents" in warnings(nobody)
    api.outage = 404  # what a real server says when the address lacks its /api/v1
    assert f"HTTP 404 from {api.url}/agents" in warnings(api.url)
    api.outage = 500
    broken = warnings(api.url)
    assert f"HTTP 500 from {api.url}/agents" in broken
    assert "unreachable" not in broken  # it answered


def test_a_rejected_batch_stops_recording_that_run_only(
    sdk: StubApi, caplog: pytest.LogCaptureFixture
) -> None:
    sdk.fail_next(1, 422)
    with caplog.at_level(logging.WARNING, logger="ghostwatch"):
        with gw.execution() as rejected:
            with rejected.step("a"):
                pass
            assert gw.flush() is False  # the two events were dropped
            with rejected.step("b"):
                pass
        with gw.execution() as healthy, healthy.step("c"):
            pass
        assert gw.flush() is False
    assert [event["payload"].get("name") for event in sdk.events() if event["type"] == "step.started"] == [
        "c"
    ]
    assert any("stub failure 422" in record.message for record in caplog.records)


@pytest.mark.parametrize("first", ["step", "log"])
def test_a_run_that_ghostwatch_timed_out_keeps_its_log_lines(
    sdk: StubApi, caplog: pytest.LogCaptureFixture, first: str
) -> None:
    with caplog.at_level(logging.WARNING, logger="ghostwatch"):
        with gw.execution() as run:
            with run.step("slow"):
                assert gw.flush() is True
                sdk.timed_out_at = 2  # the next seq after step.started
                if first == "log":
                    run.log("takes the timeout's seq")
            run.log("one")
            assert gw.flush() is False
            with run.step("later"):
                run.log("two")
            assert gw.flush() is False
        assert gw.flush() is False  # the end of the run was dropped as well
        assert gw._sdk.transport.pending_count() == 0
    logs = [event["payload"]["message"] for event in sdk.events() if event["type"] == "log"]
    assert logs == ["one", "two"]
    assert types(sdk.events()) == ["step.started", "log", "log"]
    dropped = 1 if first == "step" else 2
    assert [record.message for record in caplog.records] == [
        f"Ghostwatch: dropped {dropped} event(s) of a run and records only its log lines from now on: "
        f"HTTP 409 from {sdk.url}/executions/{run.id}/events: timed out"
    ]


def test_events_are_sent_in_the_background_once_a_batch_is_full(api: StubApi) -> None:
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=60, batch_size=4)
    with gw.execution() as run:
        wait_until_open(run)
        with run.step("one"), run.step("two"):
            assert api.events() == []  # two events queued, below the batch size
        assert wait_for(lambda: len(api.events()) == 4), api.events()
        assert [event["seq"] for event in api.events()] == [1, 2, 3, 4]
    assert wait_for(
        lambda: types(api.events())[-1:] == ["execution.completed"]
    )  # the terminal event is not held back


def test_events_are_sent_in_the_background_on_the_flush_interval(api: StubApi) -> None:
    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=0.05, batch_size=10_000)
    with gw.execution() as run:
        with run.step("only"):
            pass
        assert wait_for(lambda: len(api.events()) == 2), api.events()
        assert run.id is not None


def test_large_runs_are_split_into_batches_of_at_most_500(sdk: StubApi) -> None:
    with gw.execution() as run:
        for index in range(600):
            run.log(f"line {index}")
    assert gw.flush() is True
    batches = [len(body["events"]) for body in sdk.posts("/events")]
    assert batches == [500, 101]
    assert [event["seq"] for event in sdk.events()] == list(range(1, 602))


def test_seq_is_unique_and_gapless_across_threads(sdk: StubApi) -> None:
    with gw.execution() as run:

        def work(name: str) -> None:
            for _ in range(25):
                with run.step(name):
                    pass

        threads = [threading.Thread(target=work, args=(f"worker-{index}",)) for index in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert gw.flush() is True
    assert [event["seq"] for event in sdk.events()] == list(range(1, 202))


@gw.tool
async def pay(amount: int) -> dict:
    """An async tool that takes a moment and refuses large amounts."""
    await asyncio.sleep(0.02)
    if amount > 100:
        raise ValueError("card refused")
    return {"paid": amount}


@gw.llm_call(model="fake-llm")
async def think(text: str) -> dict:
    await asyncio.sleep(0)
    return {"text": text, "usage": {"input_tokens": 7, "output_tokens": 3}}


def test_an_async_tool_is_recorded_when_it_has_run(sdk: StubApi) -> None:
    async def agent() -> list[Any]:
        with gw.execution():
            assert (await think("hm"))["text"] == "hm"
            with pytest.raises(ValueError, match="card refused"):
                await pay(500)
            return await asyncio.gather(pay(1), pay(2))

    assert asyncio.run(agent()) == [{"paid": 1}, {"paid": 2}]
    assert gw.flush() is True
    events = sdk.events()
    started = {event["payload"]["step_id"]: event for event in events if event["type"] == "step.started"}
    assert [(event["payload"]["name"], event["payload"]["attempt"]) for event in started.values()] == [
        ("think", 1),
        ("pay", 1),
        ("pay", 2),
        ("pay", 2),
    ]
    assert all(event["payload"]["parent_step_id"] is None for event in started.values())
    completed = [event["payload"] for event in events if event["type"] == "step.completed"]
    assert completed[0]["output"]["text"] == "hm"
    assert (completed[0]["tokens_input"], completed[0]["tokens_output"]) == (7, 3)
    assert sorted(step["output"]["paid"] for step in completed[1:]) == [1, 2]
    (failed,) = [event for event in events if event["type"] == "step.failed"]
    assert failed["payload"]["error"]["message"] == "card refused"
    began = started[failed["payload"]["step_id"]]["timestamp"]
    assert datetime.fromisoformat(failed["timestamp"][:-1]) - datetime.fromisoformat(began[:-1]) >= timedelta(
        milliseconds=19
    )


def test_a_cancelled_async_tool_is_not_recorded_as_completed(sdk: StubApi) -> None:
    async def agent() -> None:
        with gw.execution(), pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(pay(1), timeout=0.001)

    asyncio.run(agent())
    assert gw.flush() is True
    assert "step.completed" not in types(sdk.events())
    (failed,) = [event for event in sdk.events() if event["type"] == "step.failed"]
    assert failed["payload"]["error"]["type"] == "CancelledError"


def test_an_agents_metadata_may_be_anything(api: StubApi) -> None:
    agent = gw.Agent(slug="a", name="A", metadata={"home": Path("agents"), "tools": {"search"}})
    gw.init(agent=agent, api_url=api.url, api_key=API_KEY)
    with gw.execution():
        pass
    assert gw.flush()
    (registered,) = [body for path, body, _ in api.requests if path == "/agents"]
    assert registered["metadata"] == {"home": repr(Path("agents")), "tools": ["search"]}
    assert types(api.events()) == ["execution.completed"]


def test_a_large_value_is_cut_before_it_waits_in_memory(sdk: StubApi) -> None:
    text = "é" * 100_000
    with gw.execution(input={"text": text}) as run:
        with run.step("read", input=[text]) as step:
            step.output = text
        run.output = {"text": "short"}
    gw.flush()
    started, completed, ended = sdk.events()
    marker = {"_truncated": True, "original_bytes": 200_002, "preview": "é" * 2000}
    assert completed["payload"]["output"] == marker
    assert started["payload"]["input"] == {**marker, "original_bytes": 200_004, "preview": '["' + "é" * 1998}
    (created,) = [body for path, body, _ in sdk.requests if path == "/executions"]
    assert created["input"]["original_bytes"] == 200_011
    assert ended["payload"]["output"] == {"text": "short"}
    assert step.output == text  # only the copy that is sent is cut


def test_a_decorator_that_hides_an_async_tool_is_named(
    sdk: StubApi, caplog: pytest.LogCaptureFixture
) -> None:
    def other_decorator(function: Any) -> Any:
        return lambda amount: function(amount)

    @gw.tool(name="refund")
    @other_decorator
    async def refund(amount: int) -> int:
        return amount

    async def agent() -> list[int]:
        with gw.execution():
            return [await refund(1), await refund(2)]

    assert asyncio.run(agent()) == [1, 2]
    (record,) = caplog.records
    assert "refund returned something to be awaited" in record.message


def test_a_decorated_async_function_is_still_one_and_works_outside_a_run() -> None:
    assert inspect.iscoroutinefunction(pay)
    assert not inspect.iscoroutinefunction(web_search)
    assert asyncio.run(pay(5)) == {"paid": 5}


def in_a_thread(function: Any, *args: Any) -> None:
    thread = threading.Thread(target=function, args=args)
    thread.start()
    thread.join()


def test_a_call_from_another_thread_belongs_to_the_only_open_run(sdk: StubApi) -> None:
    with gw.execution():
        in_a_thread(web_search, "q", 1)
    in_a_thread(web_search, "after the run", 1)
    assert gw.flush() is True
    assert [event["payload"].get("input") for event in sdk.events() if event["type"] == "step.started"] == [
        {"query": "q", "limit": 1}
    ]


def test_a_call_from_another_thread_is_not_guessed_between_two_runs(
    sdk: StubApi, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="ghostwatch"), gw.execution(), gw.execution():
        in_a_thread(web_search, "q", 1)
        in_a_thread(web_search, "q", 1)
    assert gw.flush() is True
    assert "step.started" not in types(sdk.events())
    (warning,) = [record.message for record in caplog.records]
    assert "copy_context" in warning


def test_a_call_outside_any_run_of_its_own_thread_is_not_recorded(sdk: StubApi) -> None:
    outside = contextvars.copy_context()  # e.g. another asyncio task of the same thread
    with gw.execution():
        outside.run(web_search, "q", 1)
    assert gw.flush() is True
    assert "step.started" not in types(sdk.events())


def test_two_runs_share_one_agent_registration(sdk: StubApi) -> None:
    for _ in range(2):
        with gw.execution():
            pass
    assert gw.flush() is True
    assert len(sdk.posts("/agents")) == 1
    assert len(sdk.posts("/executions")) == 2
    assert len({path for path, _, _ in sdk.requests if path.endswith("/events")}) == 2


def test_replay_fields_are_sent_when_given(sdk: StubApi) -> None:
    with gw.execution(replay_of="exe_" + "1" * 32, replay_id="rpl_" + "2" * 32):
        pass
    gw.flush()
    (created,) = sdk.posts("/executions")
    assert (created["replay_of"], created["replay_id"]) == ("exe_" + "1" * 32, "rpl_" + "2" * 32)


def test_clock_controls_every_timestamp(api: StubApi) -> None:
    now = [datetime(2026, 11, 1, 9, 0, 0, tzinfo=timezone.utc)]

    def clock() -> datetime:
        now[0] += timedelta(milliseconds=250)
        return now[0]

    gw.init(agent=AGENT, api_url=api.url, api_key=API_KEY, flush_interval=60, batch_size=10_000, clock=clock)
    with gw.execution() as run, run.step("only"):
        pass
    gw.flush()
    assert api.posts("/executions")[0]["started_at"] == "2026-11-01T09:00:00.250Z"
    assert [event["timestamp"] for event in api.events()] == [
        "2026-11-01T09:00:00.500Z",
        "2026-11-01T09:00:00.750Z",
        "2026-11-01T09:00:01.000Z",
    ]


def test_without_init_the_agent_runs_and_nothing_is_recorded(
    api: StubApi, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="ghostwatch"):
        for _ in range(2):
            with gw.execution(input={}) as run, run.step("plan") as step:
                step.output = web_search("q", 1)
    assert step.output == {"results": ["q-0"]}
    assert gw.flush() is True
    assert api.requests == []
    assert [record.message for record in caplog.records].count(
        "Ghostwatch: execution() used before init(); the agent runs normally but nothing is recorded"
    ) == 1


def test_llm_calls_are_recorded_with_model_and_token_usage(sdk: StubApi) -> None:
    @gw.llm_call(model="demo-llm")
    def summarize(prompt: str) -> dict:
        return {"text": prompt.upper(), "usage": {"input_tokens": 12, "output_tokens": 3}}

    @gw.llm_call
    def classify(text: str) -> str:
        return "billing"

    assert summarize("outside a run")["text"] == "OUTSIDE A RUN"
    with gw.execution() as run:
        assert summarize("hello")["text"] == "HELLO"
        assert classify("my invoice is wrong") == "billing"
    assert gw.last_execution() is run
    gw.flush()

    started = [event["payload"] for event in sdk.events() if event["type"] == "step.started"]
    completed = [event["payload"] for event in sdk.events() if event["type"] == "step.completed"]
    assert [(s["name"], s["step_type"], s["model"], s["tool_name"]) for s in started] == [
        ("summarize", "llm_call", "demo-llm", None),
        ("classify", "llm_call", None, None),
    ]
    assert (started[0]["input"], started[0]["metadata"]) == ({"prompt": "hello"}, {})
    assert (completed[0]["tokens_input"], completed[0]["tokens_output"]) == (12, 3)
    assert completed[0]["output"] == {"text": "HELLO", "usage": {"input_tokens": 12, "output_tokens": 3}}
    assert (completed[1]["tokens_input"], completed[1]["tokens_output"], completed[1]["output"]) == (
        None,
        None,
        "billing",
    )


def test_last_execution_is_none_before_any_run() -> None:
    assert gw.last_execution() is None


def test_a_tool_that_does_not_declare_side_effects_is_treated_as_having_them(sdk: StubApi) -> None:
    @gw.tool
    def send_email(to: str) -> str:
        return "sent"

    @gw.tool(name="lookup")
    def find(key: str) -> str:
        return key

    assert send_email.__ghostwatch_tool__ == {"name": "send_email", "side_effects": True}
    assert find.__ghostwatch_tool__ == {"name": "lookup", "side_effects": True}  # unknown means unsafe
    assert web_search.__ghostwatch_tool__ == {"name": "web_search", "side_effects": False}
    with gw.execution():
        send_email("a@example.test")
    gw.flush()
    started = [event["payload"] for event in sdk.events() if event["type"] == "step.started"]
    assert started[0]["metadata"] == {"side_effects": True}  # and an ordinary run carries no replay_source


def test_a_tool_can_declare_that_it_may_repeat(sdk: StubApi) -> None:
    @gw.tool(side_effects=False, may_repeat=True)
    def check_job(job_id: str) -> str:
        return "pending"

    with gw.execution():
        check_job("J-1")
        web_search("not declared")
    gw.flush()
    started = [event["payload"] for event in sdk.events() if event["type"] == "step.started"]
    assert started[0]["metadata"] == {"side_effects": False, "may_repeat": True}
    assert started[1]["metadata"] == {"side_effects": False}


@pytest.mark.parametrize(
    ("given", "sent"), [("prod", ["prod"]), (5, ["5"]), (("a", 7), ["a", "7"]), (None, []), ("", [])]
)
def test_tags_that_are_not_a_list_do_not_lose_the_run(sdk: StubApi, given: Any, sent: list[str]) -> None:
    with gw.execution(tags=given):
        pass
    assert gw.flush()
    (created,) = sdk.posts("/executions")
    assert created["tags"] == sent


def test_settings_that_are_not_a_dict_do_not_lose_the_run(sdk: StubApi) -> None:
    with gw.execution(config="fast"):  # type: ignore[arg-type]
        pass
    assert gw.flush()
    (created,) = sdk.posts("/executions")
    assert created["config"] == {"value": "fast"}


@pytest.mark.parametrize("step_type", ["custom", "tool_call"])
def test_metadata_that_is_not_a_dict_does_not_reach_the_agent(sdk: StubApi, step_type: str) -> None:
    with gw.execution() as run, run.step("plan", step_type, metadata=["draft", 2]):  # type: ignore[arg-type]
        pass
    assert gw.flush()
    assert sdk.events()[0]["payload"]["metadata"] == {"value": ["draft", 2]}


def test_an_object_that_fails_to_load_is_the_only_thing_missing(sdk: StubApi) -> None:
    """Some objects load what they stand for when they are first looked at, also by `isinstance`."""

    class Lazy:
        @property
        def __class__(self) -> Any:
            raise RuntimeError("no connection to the database")

        def __repr__(self) -> str:
            raise RuntimeError("no connection to the database")

    @gw.tool(side_effects=False)
    def find_user() -> Any:
        return user

    user, shown = Lazy(), "<Lazy that cannot be shown>"
    with gw.execution(input=Lazy(), config={"user": Lazy(), "a": 1}, tags=[Lazy()]) as run:
        with run.step("plan", input=Lazy(), metadata={"user": Lazy(), "a": 1}):  # type: ignore[arg-type]
            pass
        run.log(Lazy())  # type: ignore[arg-type]
        assert find_user() is user
    assert gw.flush()
    (created,) = sdk.posts("/executions")
    assert (created["input"], created["config"], created["tags"]) == (shown, {"user": shown, "a": 1}, [shown])
    started, _, log, _, found, _ = (event["payload"] for event in sdk.events())
    assert (started["input"], started["metadata"]) == (shown, {"user": shown, "a": 1})
    assert (log["message"], found["output"]) == (shown, shown)


def test_the_warning_about_a_refused_run_names_the_field(
    sdk: StubApi, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    problem = {"loc": ["body", "config", "timeout_ms"], "msg": "Input should be greater than 0"}
    error = {"code": "validation_error", "message": "Request validation failed.", "details": [problem]}
    monkeypatch.setattr(sdk, "_respond", lambda path, body, authorization: (422, {"error": error}))
    with gw.execution(config={"timeout_ms": -1}):
        pass
    assert gw.flush() is False
    assert "Request validation failed. config.timeout_ms: Input should be greater than 0" in caplog.text


def test_a_run_that_cannot_be_described_does_not_hold_up_the_others(
    sdk: StubApi, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    describe = gw.Execution.create_payload

    def fail_for_the_first(run: gw.Execution) -> dict[str, Any]:
        if run.input == "first":
            raise RuntimeError("broken")
        return describe(run)

    monkeypatch.setattr(gw.Execution, "create_payload", fail_for_the_first)
    for name in ("first", "second"):
        with gw.execution(input=name):
            pass
    assert gw.flush() is False
    assert [post["input"] for post in sdk.posts("/executions")] == ["second"]
    (warning,) = caplog.records
    assert "dropped 1 event(s) of a run and stopped recording it" in warning.message
