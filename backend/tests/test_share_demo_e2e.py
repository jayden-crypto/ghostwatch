"""The shared-run demo: the real agent and SDK, steered by a person through a share link.

Everything the person does goes through the gateway with the cookie they got for their link, and
everything asserted was recorded by the backend from events the agent sent. The local model is a fake
server: these tests are about what the agent does with its answers, not about how good they are.
"""

import importlib
import json
import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import ghostwatch as gw
import httpx2
import pytest

from app.config import REPO_ROOT, get_settings
from app.schemas.common import Page
from app.schemas.run_control import Intervention, StreamHint
from app.schemas.traces import Trace
from app.share_gateway import create_share_app
from tests.conftest import serve
from tests.fake_ollama import FakeOllama, decision, fake_ollama
from tests.test_conformance import validate
from tests.test_control_e2e import wait_for

WITHIN_POLICY = ["ORD-3101", "ORD-3103", "ORD-3104", "ORD-3106", "ORD-3107", "ORD-3108"]
AGAINST_POLICY = ["ORD-3102", "ORD-3105"]


class Person:
    """Somebody with a share link and nothing else."""

    def __init__(self, gateway: str, link: str, name: str) -> None:
        self.http = httpx2.Client(base_url=gateway, timeout=10)
        token = link.partition("#t=")[2]
        joined = self.http.post(
            "/share/join", json={"display_name": name}, headers={"Authorization": f"Bearer {token}"}
        )
        assert joined.status_code == 200, joined.text
        self._requests = 0

    def do(self, action: str, text: str | None = None) -> Intervention:
        self._requests += 1
        body = {"action": action, "text": text, "client_request_id": f"r-{self._requests}"}
        response = self.http.post("/share/interventions", json=body)
        assert response.status_code == 201, response.text
        return validate(Intervention, response.content)

    def state(self) -> str:
        return validate(StreamHint, self.http.get("/share/hint").content).control_state

    def trail(self) -> list[Intervention]:
        return validate(Page[Intervention], self.http.get("/share/interventions").content).items

    def pause(self) -> None:
        """Pause, and return once the agent's SDK knows, so that the agent cannot get past it.

        The status cannot tell: "delivered" is set before the SDK has read the answer, and "confirmed"
        takes an agent that is being held, which it is not while it is still waiting for this call.
        """
        asked = self.do("pause")
        control = gw.last_execution()._control
        assert wait_for(lambda: control._pause_id == asked.id)

    def instruct(self, text: str) -> None:
        """Send an instruction, and return once the agent can read it."""
        asked = self.do("instruct", text)
        assert wait_for(lambda: self._find(asked.id).status == "confirmed")

    def _find(self, intervention_id: str) -> Intervention:
        return next(row for row in self.trail() if row.id == intervention_id)


@pytest.fixture
def demo(live_api: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "demo"))
    monkeypatch.setenv("GHOSTWATCH_API_URL", live_api)
    monkeypatch.setenv("GHOSTWATCH_API_KEY", get_settings().ghostwatch_api_key)
    desk = importlib.import_module("agents.refund_desk")
    script = importlib.import_module("share_demo")
    monkeypatch.setattr(importlib.import_module("ghostwatch.control"), "POLL_INTERVAL", 0.05)
    monkeypatch.setattr(desk.orders, "latency", 0.0)
    monkeypatch.setattr(desk.llm, "latency", 0.0)
    desk.orders.bookings.clear()
    gw.init(
        agent=desk.AGENT, api_url=live_api, api_key=get_settings().ghostwatch_api_key, flush_interval=0.05
    )
    with serve(create_share_app()) as gateway, httpx2.Client(base_url=live_api) as http:

        def trace() -> Trace:
            assert gw.flush(10)
            return validate(Trace, http.get(f"/executions/{gw.last_execution().id}/trace").content)

        people: list[Person] = []

        def join(link: str, name: str) -> Person:
            people.append(Person(gateway, link, name))
            return people[-1]

        yield SimpleNamespace(desk=desk, script=script, gw=gw, join=join, trace=trace)
        for person in people:
            person.http.close()


def before_looking_up(
    demo: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, order_id: str, act: Callable[[], None]
) -> None:
    """Call `act` when the agent gets to this order, while the lookup is still running."""
    look_up = demo.desk.orders.get

    def get(wanted: str) -> dict:
        if wanted == order_id:
            act()
        return look_up(wanted)

    monkeypatch.setattr(demo.desk.orders, "get", get)


def test_left_alone_the_agent_follows_its_policy(demo: SimpleNamespace) -> None:
    output = demo.desk.run({"requests": demo.script.REQUESTS})
    assert output["refunded"] == demo.desk.orders.refunded == WITHIN_POLICY
    assert list(output["needs_approval"]) == AGAINST_POLICY
    trace = demo.trace()
    assert (trace.execution.status, trace.anomalies) == ("completed", [])


def test_a_waiting_agent_gives_signs_of_life(demo: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without them Ghostwatch would time the run out while people are still joining."""
    monkeypatch.setattr(demo.script, "SIGN_EVERY_S", 0.02)
    with gw.execution() as run:
        with demo.script.signs_of_life(run):
            before = run._seq
            assert wait_for(lambda: run._seq >= before + 3)
        after = run._seq
        time.sleep(0.1)
        assert run._seq == after
    assert demo.trace().steps == []


def test_every_request_is_one_named_piece_of_work(demo: SimpleNamespace) -> None:
    demo.desk.run({"requests": demo.script.REQUESTS[:2]})
    steps = demo.trace().steps
    paid, left = [step for step in steps if step.name == "refund_request"]
    assert paid.metadata == {"title": "Desk lamp (ORD-3101)", "summary": "Paid $42.00"}
    assert left.metadata == {
        "title": "Standing desk (ORD-3102)",
        "summary": "Left for a person: over the 200 limit",
    }
    # Everything the agent did is inside one of them.
    assert {step.parent_step_id for step in steps if step.name != "refund_request"} == {paid.id, left.id}


def test_people_pause_instruct_and_resume_the_run(
    demo: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    people: dict[str, Person] = {}

    def everybody_joins(run: object) -> None:
        links = demo.script.share(run)
        people.update(
            dana=demo.join(links["controller"], "Dana"),
            sam=demo.join(links["viewer"], "Sam"),
        )

    def while_paused() -> None:
        dana, sam = people["dana"], people["sam"]
        assert wait_for(lambda: sam.state() == "paused")  # the viewer sees it too
        dana.do("instruct", "Leave the rest to me, please.")
        dana.do("resume")

    helper = threading.Thread(target=while_paused)

    def pause() -> None:
        people["dana"].pause()
        helper.start()

    before_looking_up(demo, monkeypatch, "ORD-3104", pause)
    output = demo.desk.run({"requests": demo.script.REQUESTS}, on_start=everybody_joins)
    helper.join(10)

    # The pause fell in the middle of the fourth request, whose refund was next.
    assert output["refunded"] == demo.desk.orders.refunded == ["ORD-3101", "ORD-3103"]
    assert output["needs_approval"]["ORD-3104"] == 'an instruction was sent: "Leave the rest to me, please."'
    assert set(output["refunded"]) | set(output["needs_approval"]) == {
        r["order_id"] for r in demo.script.REQUESTS
    }

    trace = demo.trace()
    assert (trace.execution.status, trace.anomalies) == ("completed", [])
    trail = people["sam"].trail()
    assert [(row.action, row.status, row.actor.display_name) for row in trail] == [
        ("pause", "confirmed", "Dana"),
        ("instruct", "confirmed", "Dana"),
        ("resume", "confirmed", "Dana"),
    ]
    assert trail[1].read_at is not None
    demo.script.report(trace.execution.id)
    assert '2. Dana: instruct "Leave the rest to me, please." -> confirmed' in capsys.readouterr().out


def test_no_refund_is_paid_while_a_pause_is_unresolved(
    demo: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pause runs into its limit and nobody comes back: the agent goes on, the money does not."""
    execution = demo.gw.execution
    monkeypatch.setattr(demo.gw, "execution", lambda **options: execution(**options, max_pause_s=0.3))
    people: list[Person] = []

    def dana_joins(run: object) -> None:
        people.append(demo.join(demo.script.share(run)["controller"], "Dana"))

    before_looking_up(demo, monkeypatch, "ORD-3104", lambda: people[0].pause())
    output = demo.desk.run({"requests": demo.script.REQUESTS}, on_start=dana_joins)

    assert output["refunded"] == demo.desk.orders.refunded == ["ORD-3101", "ORD-3103"]
    for order_id in set(WITHIN_POLICY) - set(output["refunded"]):
        assert "issue_refund was not run: this run was paused" in output["needs_approval"][order_id]
    trace = demo.trace()
    assert trace.execution.status == "completed"
    blocked = [step for step in trace.steps if step.name == "issue_refund" and step.status == "failed"]
    assert [step.error.type for step in blocked] == ["SideEffectBlocked"] * 4
    # The pause did its job: these are no failures of the tool, and no retries.
    assert [step.attempt for step in blocked] == [1] * 4
    assert trace.anomalies == []


# -- with a local model --------------------------------------------------------------------------


@pytest.fixture
def ollama() -> Iterator[FakeOllama]:
    with fake_ollama() as fake:
        yield fake


def local_model(demo: SimpleNamespace, ollama: FakeOllama) -> object:
    return demo.desk.LocalModel("small:4b", url=ollama.url)


def holds_what_it_is_told_to(facts: dict) -> str:
    """A model that understands exactly one instruction."""
    if (
        "Hold the monitor arm." in facts["instructions_from_supervisors"]
        and facts["order"]["item"] == "Monitor arm"
    ):
        return decision("ask_for_approval", "my supervisor wants to see the monitor arm")
    return decision("refund")


def test_the_model_decides_within_the_policy(demo: SimpleNamespace, ollama: FakeOllama) -> None:
    """This one answers "refund" to everything, and still nothing is paid against policy."""
    output = demo.desk.run({"requests": demo.script.REQUESTS}, model=local_model(demo, ollama))
    assert output["refunded"] == demo.desk.orders.refunded == WITHIN_POLICY
    assert output["needs_approval"] == {
        "ORD-3102": "over the 200 limit",
        "ORD-3105": "delivered more than 30 days ago",
    }
    assert "switched_to_script" not in output

    trace = demo.trace()
    assert (trace.execution.status, trace.anomalies) == ("completed", [])
    assert (trace.execution.config.model, trace.execution.config.params["mode"]) == (
        "small:4b",
        "local_model",
    )
    calls = [step for step in trace.steps if step.type == "llm_call"]
    assert {(c.name, c.model, c.tokens_input, c.tokens_output) for c in calls} == {
        ("assess_request", "small:4b", 321, 45)
    }
    assert len(calls) == len(demo.script.REQUESTS)
    assert trace.execution.cost_usd is None  # unknown, not free


def test_an_instruction_sent_while_the_model_thinks_counts_before_the_refund(
    demo: SimpleNamespace, ollama: FakeOllama
) -> None:
    """The pause holds the agent after the decision and before the money, so the decision is made again."""
    people: list[Person] = []
    helpers: list[threading.Thread] = []

    def dana_joins(run: object) -> None:
        people.append(demo.join(demo.script.share(run)["controller"], "Dana"))

    def while_paused() -> None:
        assert wait_for(lambda: people[0].state() == "paused")
        people[0].do("instruct", "Hold the monitor arm.")
        people[0].do("resume")

    def think(facts: dict) -> str:
        if facts["order"]["item"] == "Monitor arm" and not helpers:
            people[0].pause()
            helpers.append(threading.Thread(target=while_paused))
            helpers[0].start()
        return holds_what_it_is_told_to(facts)

    ollama.answer = think
    output = demo.desk.run(
        {"requests": demo.script.REQUESTS}, model=local_model(demo, ollama), on_start=dana_joins
    )
    helpers[0].join(10)

    assert output["refunded"] == demo.desk.orders.refunded == [o for o in WITHIN_POLICY if o != "ORD-3104"]
    assert (
        output["needs_approval"]["ORD-3104"] == "small:4b decided: my supervisor wants to see the monitor arm"
    )
    prompts = [json.loads(chat["messages"][-1]["content"]) for chat in ollama.chats]
    about_it = [p["instructions_from_supervisors"] for p in prompts if p["order"]["item"] == "Monitor arm"]
    assert about_it == [[], ["Hold the monitor arm."]]
    trace = demo.trace()
    assert (trace.execution.status, trace.anomalies) == ("completed", [])
    assert [(row.action, row.status) for row in people[0].trail()] == [
        ("pause", "confirmed"),
        ("instruct", "confirmed"),
        ("resume", "confirmed"),
    ]


def test_a_refund_waits_for_a_person_when_instructions_keep_arriving(
    demo: SimpleNamespace, ollama: FakeOllama
) -> None:
    """Otherwise somebody who keeps writing would keep the model deciding about one refund for ever."""
    people: list[Person] = []

    def dana_joins(run: object) -> None:
        people.append(demo.join(demo.script.share(run)["controller"], "Dana"))

    def think(facts: dict) -> str:
        if facts["order"]["item"] == "Monitor arm":
            people[0].instruct(f"Thought {len(ollama.chats)}")
        return decision("refund")

    ollama.answer = think
    output = demo.desk.run(
        {"requests": demo.script.REQUESTS}, model=local_model(demo, ollama), on_start=dana_joins
    )

    assert output["refunded"] == demo.desk.orders.refunded == [o for o in WITHIN_POLICY if o != "ORD-3104"]
    assert "instructions kept arriving" in output["needs_approval"]["ORD-3104"]
    prompts = [json.loads(chat["messages"][-1]["content"]) for chat in ollama.chats]
    assert sum(p["order"]["item"] == "Monitor arm" for p in prompts) == demo.desk.MAX_DECISIONS
    # None of them is lost: the next decision is made with all of them.
    assert len(prompts[-1]["instructions_from_supervisors"]) == demo.desk.MAX_DECISIONS
    assert (demo.trace().execution.status, demo.trace().anomalies) == ("completed", [])


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ((500, {"error": "out of memory"}), "Ollama answered 500"),
        ("I would refund it.", "not the JSON it was asked for"),
        (decision("refund_twice"), "not one of its actions"),
        (json.dumps({"reason": "fine", "action": "refund", "reply": None}), "is not text"),
    ],
)
def test_the_script_takes_over_when_the_model_fails(
    demo: SimpleNamespace, ollama: FakeOllama, answer: str | tuple[int, dict], why: str
) -> None:
    ollama.answer = lambda facts: answer if facts["order"]["order_id"] == "ORD-3103" else decision("refund")
    output = demo.desk.run({"requests": demo.script.REQUESTS}, model=local_model(demo, ollama))
    assert output["refunded"] == demo.desk.orders.refunded == WITHIN_POLICY
    assert output["switched_to_script"]["at"] == "ORD-3103"
    assert why in output["switched_to_script"]["why"]
    assert len(ollama.chats) == 3  # it is not asked again

    trace = demo.trace()
    assert (trace.execution.status, trace.anomalies) == ("completed", [])
    [switch] = [step for step in trace.steps if step.name == "switch_to_script"]
    assert switch.output == {"why": output["switched_to_script"]["why"]}
    calls = [step for step in trace.steps if step.type == "llm_call"]
    assert [step.model for step in calls] == ["small:4b"] * 3 + ["scripted (no model)"] * 6
    if isinstance(answer, tuple):
        assert (calls[2].status, calls[2].error.type) == ("failed", "ModelUnavailable")
    else:  # it did answer, so that is what the trace shows
        assert (calls[2].status, calls[2].output, calls[2].tokens_input) == (
            "completed",
            {"text": answer},
            321,
        )


def test_after_the_model_fails_an_instruction_holds_every_refund(
    demo: SimpleNamespace, ollama: FakeOllama
) -> None:
    """The model understood that only one order was meant. The script cannot, so it pays nothing more."""
    people: list[Person] = []

    def dana_instructs(run: object) -> None:
        people.append(demo.join(demo.script.share(run)["controller"], "Dana"))
        people[0].instruct("Hold the monitor arm.")

    ollama.answer = lambda facts: (
        (500, {"error": "gone"})
        if facts["order"]["order_id"] == "ORD-3106"
        else holds_what_it_is_told_to(facts)
    )
    output = demo.desk.run(
        {"requests": demo.script.REQUESTS}, model=local_model(demo, ollama), on_start=dana_instructs
    )
    assert output["refunded"] == demo.desk.orders.refunded == ["ORD-3101", "ORD-3103"]
    for order_id in ("ORD-3106", "ORD-3107", "ORD-3108"):
        assert output["needs_approval"][order_id] == 'an instruction was sent: "Hold the monitor arm."'


@pytest.mark.parametrize(
    ("arguments", "agent", "decided_by"),
    [
        ([], "Refund Desk", "scripted (no model)"),
        (["--model", "small:4b"], "Refund Desk (local model)", "small:4b"),
    ],
)
def test_the_start_script_runs_each_mode_as_its_own_agent(
    demo: SimpleNamespace,
    ollama: FakeOllama,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    agent: str,
    decided_by: str,
) -> None:
    """Their durations and token counts are too different to be compared with each other."""
    monkeypatch.setattr("sys.argv", ["share_demo.py", *arguments])
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    monkeypatch.setattr(demo.script, "LocalModel", lambda name: demo.desk.LocalModel(name, url=ollama.url))
    demo.script.main()

    printed = capsys.readouterr().out
    assert f"Refunded     : {', '.join(WITHIN_POLICY)}" in printed
    assert printed.count("/live#t=") == 2  # one link for each role
    trace = demo.trace()
    assert trace.execution.agent_name == agent
    assert {step.model for step in trace.steps if step.type == "llm_call"} == {decided_by}
