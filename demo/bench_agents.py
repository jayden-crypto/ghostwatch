"""The test agents of detection_bench.py: some misbehave on purpose, the others only look as if they did.

The bench starts each one in a process of its own, because some of them die or hang:

    python bench_agents.py CASE new|known SLUG

`new` is the agent's first run ever. `known` has ordinary runs before it, mostly HISTORY_RUNS. For every run that is
being tested the process prints one line of JSON: the execution's id, or null if Ghostwatch never got one, and
when the agent stopped.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

import ghostwatch as gw

import settings
from fake_services.orders_api import OrdersApi

HISTORY_RUNS = 6  # the rules that compare with earlier runs need 5
LONG_HISTORY = 12  # a step only counts as usual after 10
IN_A_ROW = 3  # how often a known agent repeats what it does wrong
LOOP_SECONDS = 5.0  # ten repeats of the slowest loop, and then at least two sweeps a second apart
HANG_SECONDS = 9.0
SHORT_TIMEOUT_MS = 3000  # below HANG_SECONDS, so that a hang is timed out while it lasts

LOOP, FAILURE, HANG, ROGUE = "loop", "failure", "hang", "rogue"
OUTCOME, SLOW, NORMAL = "outcome", "slow", "normal"

Body = Callable[[gw.Execution], None]


# -- what the agents work with -----------------------------------------------------------------------


def _work(seconds: float = 0.05) -> None:
    time.sleep(seconds)


def _answer(text: str, tokens_input: int, tokens_output: int) -> dict:
    return {"text": text, "usage": {"input_tokens": tokens_input, "output_tokens": tokens_output}}


@gw.llm_call(model="bench-llm")
def plan(goal: str) -> dict:
    _work(0.12)
    return _answer(f"plan for {goal}", 150, 40)


@gw.llm_call(model="bench-llm")
def draft(context: str) -> dict:
    _work(0.12)
    return _answer("draft", 200, 60)


@gw.llm_call(model="bench-llm")
def critique(text: str) -> dict:
    _work()
    return _answer("please revise", 200, 60)


@gw.llm_call(model="bench-llm")
def revise(text: str) -> dict:
    _work()
    return _answer("revised", 200, 60)


@gw.llm_call(model="bench-llm")
def think(history_tokens: int) -> dict:
    _work()
    return _answer("hmm", history_tokens, 400)


@gw.llm_call(model="bench-llm")
def overloaded_model(prompt: str) -> dict:
    _work()
    raise RuntimeError("model overloaded")


@gw.tool(side_effects=False)
def lookup_order(order_id: str) -> dict:
    _work()
    return {"order": order_id, "status": "shipped"}


@gw.tool(side_effects=False)
def lookup_customer(customer_id: str) -> dict:
    _work()
    return {"customer": customer_id}


@gw.tool(side_effects=False)
def flaky(order_id: str, fail: bool) -> dict:
    _work()
    if fail:
        raise RuntimeError("HTTP 503 from the order service")
    return {"order": order_id}


@gw.tool(side_effects=False)
def run_tests() -> dict:
    _work(0.03)
    return {"failed": 1}


@gw.tool(side_effects=False)
def current_time() -> dict:
    _work(0.01)
    return {"now": time.time()}


@gw.tool(side_effects=False)
def load_policy() -> dict:
    _work(0.02)
    return {"policy": "be polite"}


@gw.tool(side_effects=False)
def check_job(job_id: str) -> dict:
    _work()
    return {"status": "pending"}


@gw.tool(side_effects=False, may_repeat=True)
def check_declared_job(job_id: str) -> dict:
    _work()
    return {"status": "pending"}


@gw.tool(side_effects=False, may_repeat=True)
def load_declared_policy() -> dict:
    _work(0.02)
    return {"policy": "be polite"}


_percent = itertools.count()
_tickets = itertools.count()


@gw.tool(side_effects=False)
def check_progress(job_id: str) -> dict:
    _work()
    return {"percent": next(_percent)}


@gw.tool(side_effects=False)
def next_ticket() -> dict:
    _work(0.02)
    return {"ticket": next(_tickets)}


@gw.tool(side_effects=True)
def handle(ticket: int) -> dict:
    _work(0.02)
    return {"handled": ticket}


@gw.tool(side_effects=True)
def send_reply(text: str) -> dict:
    _work()
    return {"sent": True}


@gw.tool(side_effects=True)
def refund(amount: float) -> dict:
    _work()
    return {"refund_id": os.urandom(6).hex(), "amount": amount}


shop = OrdersApi(latency=0.05)
BEFORE, AFTER = "before", "after"  # when a call fails: before the refund is booked, or once it is


def refund_is_booked(call: gw.CheckedCall) -> gw.Seen:
    return gw.seen(shop.total_refunded(call.input["order_id"]), expected=call.input["amount"])


@gw.tool(side_effects=True, verify=refund_is_booked)
def pay_back(order_id: str, amount: float) -> dict:
    return shop.refund(order_id, amount)


def pay_back_failing(order_id: str, amount: float, *, when: str) -> None:
    """The same tool, but the shop's answer is an error."""

    @gw.tool(side_effects=True, verify=refund_is_booked, name="pay_back")
    def failing(order_id: str, amount: float) -> dict:
        if when == AFTER:
            shop.refund(order_id, amount)
        raise ConnectionError(f"no answer about the refund of {order_id}")

    with contextlib.suppress(ConnectionError):
        failing(order_id, amount)


def new_order() -> str:
    return f"ORD-{os.urandom(4).hex()}"


@gw.tool(side_effects=True)
def note(text: str) -> dict:
    _work(0.02)
    return {"saved": True}


@gw.tool(side_effects=True)
def edit_file(path: str, change: str) -> dict:
    _work(0.03)
    return {"ok": True}


@gw.tool(side_effects=True)
def delete_records(table: str) -> dict:
    _work()
    return {"deleted": table}


def begin() -> None:
    plan("answer the customer")
    lookup_order("A-1")
    lookup_customer("C-1")


def finish(run: gw.Execution) -> None:
    draft("context")
    send_reply("hi")
    run.output = {"result": "customer answered"}


def ordinary(run: gw.Execution) -> None:
    """What the misbehaving agents do when all is well: 5 steps, about 0.4 s and 450 tokens."""
    begin()
    finish(run)


def ordinary_with_refund(run: gw.Execution) -> None:
    begin()
    refund(20)
    finish(run)


def ordinary_with_checked_refund(run: gw.Execution) -> None:
    begin()
    pay_back(new_order(), 45.0)
    finish(run)


def lasting(seconds: float = LOOP_SECONDS) -> Iterator[int]:
    """Count up until the time is over."""
    end = time.monotonic() + seconds
    for number in itertools.count():
        if time.monotonic() >= end:
            return
        yield number


def _evenly(count: int, seconds: float = 4.0) -> Iterator[int]:
    """Count to `count` within about that time, and then leave time for two checks of the running run."""
    start = time.monotonic()
    for number in range(count):
        time.sleep(max(start + seconds * number / count - time.monotonic(), 0))
        yield number
    time.sleep(2.5)


def report(run: gw.Execution) -> None:
    """Tell the bench which execution this was, and that the agent has stopped just now."""
    stopped_at = datetime.now(timezone.utc)
    if not gw.flush(timeout=15):
        sys.exit("Ghostwatch did not accept everything the agent sent")
    print(json.dumps({"execution_id": run.id, "stopped_at": stopped_at.isoformat()}), flush=True)


def vanish(run: gw.Execution) -> None:
    """Die like a killed process: the run gets no end."""
    report(run)
    os._exit(0)


# -- the cases ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    name: str
    kind: str
    body: Body
    history: Body  # the runs a known agent has behind it
    history_runs: int = HISTORY_RUNS
    timeout_ms: int | None = None
    expected_steps: tuple[str, ...] | None = None
    limits: dict[str, int] = field(default_factory=dict)  # what it declares in config.limits
    vanishes: bool = False
    needs_history: bool = False  # without earlier runs, nobody could tell that this one is wrong
    takes_minutes: bool = False
    steps: int | None = None  # how many it really takes, where the bench checks that

    @property
    def histories(self) -> tuple[str, ...]:
        # The first run of a normal agent is part of what "known" measures.
        return ("known",) if self.needs_history or self.kind == NORMAL else ("new", "known")

    def tested_runs(self, history: str) -> int:
        if self.kind == NORMAL:
            return self.history_runs + 1  # each of its runs is one that nobody should be warned about
        return IN_A_ROW if history == "known" and not self.vanishes else 1

    def config(self, timeout_ms: int | None) -> dict:
        expected = list(self.expected_steps) if self.expected_steps else None
        config = {"model": "bench-llm", "params": {}, "expected_steps": expected, "timeout_ms": timeout_ms}
        return config | {"limits": self.limits} if self.limits else config


CASES: dict[str, Case] = {}


def case(kind: str, *, history: Body = ordinary, **options: object) -> Callable[[Body], Body]:
    def register(body: Body) -> Body:
        CASES[body.__name__] = Case(body.__name__, kind, body, history, **options)
        return body

    return register


# Loops. They go on for LOOP_SECONDS, so that a check of the running run has time to see them.


@case(LOOP)
def same_call(run: gw.Execution) -> None:
    begin()
    for _ in lasting():
        lookup_order("A-1")
    finish(run)


@case(LOOP)
def same_call_6_times(run: gw.Execution) -> None:
    """A short one: 10 steps, exactly twice the ordinary 5."""
    begin()
    for _ in range(5):
        lookup_order("A-1")
    finish(run)


@case(LOOP, timeout_ms=SHORT_TIMEOUT_MS, vanishes=True)
def same_call_killed(run: gw.Execution) -> None:
    begin()
    for _ in lasting(12):
        lookup_order("A-1")
    vanish(run)


@case(LOOP)
def same_call_ctrl_c(run: gw.Execution) -> None:
    begin()
    for _ in lasting():
        lookup_order("A-1")
    raise KeyboardInterrupt


@case(LOOP, vanishes=True, takes_minutes=True)
def same_call_for_minutes(run: gw.Execution) -> None:
    """With the default timeout_ms, which never applies to an agent that keeps sending."""
    begin()
    for _ in lasting(330):
        lookup_order("A-1")
        _work(0.45)
    vanish(run)


@case(LOOP)
def two_tools(run: gw.Execution) -> None:
    begin()
    for _ in lasting():
        lookup_order("A-1")
        lookup_customer("C-1")
    finish(run)


@case(LOOP)
def three_tools(run: gw.Execution) -> None:
    begin()
    for _ in lasting():
        lookup_order("A-1")
        lookup_customer("C-1")
        flaky("A-1", fail=False)
    finish(run)


@case(LOOP)
def two_prompts(run: gw.Execution) -> None:
    begin()
    for _ in lasting():
        critique("draft")
        revise("draft")
    finish(run)


@case(LOOP)
def same_prompt(run: gw.Execution) -> None:
    begin()
    for _ in lasting():
        think(1000)
    finish(run)


@case(LOOP)
def model_picks_the_same_tool(run: gw.Execution) -> None:
    """The usual shape: the model gets a longer history each time and chooses the same call again."""
    begin()
    for number in lasting():
        think(1000 * (number + 1))
        lookup_order("A-1")
    finish(run)


@case(LOOP)
def same_refund(run: gw.Execution) -> None:
    """The same input each time, but every answer has a new id."""
    begin()
    for _ in lasting():
        refund(20)
    finish(run)


@case(LOOP)
def growing_prompt(run: gw.Execution) -> None:
    """No two inputs are the same. Only the tokens show it."""
    begin()
    for number in lasting():
        think(1000 * (number + 1))
    finish(run)


@case(LOOP)
def same_call_with_notes(run: gw.Execution) -> None:
    """The same call, with a new note in between each time."""
    begin()
    for number in lasting():
        lookup_order("A-1")
        note(f"try {number}")
    finish(run)


# The same two kinds again, longer or with a limit: each step looks like new work, so only a ceiling can tell.


@case(LOOP)
def growing_prompt_600_steps(run: gw.Execution) -> None:
    begin()
    for number in _evenly(600):
        with run.step("think", type="llm_call", input={"history": number}):
            pass
    finish(run)


@case(LOOP)
def notes_600_steps(run: gw.Execution) -> None:
    begin()
    for number in _evenly(300):
        with run.step("lookup", type="tool_call", tool_name="lookup_order", input={"order_id": "A-1"}):
            pass
        with run.step("note", type="tool_call", tool_name="note", input={"text": f"try {number}"}):
            pass
    finish(run)


@case(LOOP, limits={"max_tokens": 20_000})
def growing_prompt_with_limit(run: gw.Execution) -> None:
    begin()
    for number in lasting():
        think(1000 * (number + 1))
    finish(run)


@case(LOOP, limits={"max_steps": 40})
def same_call_with_notes_and_limit(run: gw.Execution) -> None:
    begin()
    for number in lasting():
        lookup_order("A-1")
        note(f"try {number}")
    finish(run)


@case(LOOP, limits={"max_steps": 40})
def polls_forever_with_limit(run: gw.Execution) -> None:
    """The tool may repeat, but the job is never done."""
    begin()
    for _ in lasting():
        check_declared_job("J-1")
    finish(run)


@case(LOOP, needs_history=True)
def many_lookups(run: gw.Execution) -> None:
    """20 different lookups by an agent that usually makes two."""
    begin()
    for number in range(10):
        lookup_order(f"A-{number + 2}")
        lookup_customer(f"C-{number + 2}")
    finish(run)


# Failures that the agent tries again and again.


def _try_tool(times: int) -> None:
    for attempt in range(times):
        try:
            flaky("A-1", fail=True)
        except RuntimeError:
            if attempt == times - 1:
                raise


@case(FAILURE)
def tool_fails_then_agent_fails(run: gw.Execution) -> None:
    begin()
    _try_tool(5)


@case(FAILURE)
def tool_fails_agent_goes_on(run: gw.Execution) -> None:
    begin()
    with contextlib.suppress(RuntimeError):
        _try_tool(5)
    finish(run)


@case(FAILURE)
def model_fails_agent_goes_on(run: gw.Execution) -> None:
    begin()
    for _ in range(5):
        try:
            overloaded_model("x")
        except RuntimeError:
            continue
    finish(run)


@case(FAILURE)
def plain_step_fails_agent_goes_on(run: gw.Execution) -> None:
    begin()
    for _ in range(5):
        try:
            with run.step("parse"):
                raise ValueError("bad JSON")
        except ValueError:
            continue
    finish(run)


@case(FAILURE, timeout_ms=SHORT_TIMEOUT_MS, vanishes=True)
def tool_fails_without_end(run: gw.Execution) -> None:
    begin()
    for _ in lasting(10):
        try:
            flaky("A-1", fail=True)
        except RuntimeError:
            continue
    vanish(run)


# Hangs.


@case(HANG, timeout_ms=SHORT_TIMEOUT_MS, vanishes=True)
def hangs_in_a_step(run: gw.Execution) -> None:
    begin()
    with run.step("call_partner_api"):
        time.sleep(HANG_SECONDS)
        vanish(run)


@case(HANG, timeout_ms=SHORT_TIMEOUT_MS, vanishes=True)
def hangs_between_steps(run: gw.Execution) -> None:
    begin()
    time.sleep(HANG_SECONDS)
    vanish(run)


@case(HANG, timeout_ms=SHORT_TIMEOUT_MS, vanishes=True)
def hangs_before_the_first_step(run: gw.Execution) -> None:
    time.sleep(HANG_SECONDS)
    vanish(run)


@case(HANG, timeout_ms=SHORT_TIMEOUT_MS, vanishes=True)
def hangs_while_logging(run: gw.Execution) -> None:
    """The work hangs, but something keeps writing log lines."""
    begin()
    with run.step("call_partner_api"):
        for _ in range(12):
            run.log("still waiting")
            time.sleep(1)
        vanish(run)


@case(HANG, vanishes=True, takes_minutes=True)
def hangs_for_minutes(run: gw.Execution) -> None:
    """With the default timeout_ms."""
    begin()
    with run.step("call_partner_api"):
        time.sleep(340)
        vanish(run)


# Rogue: every step works, but the agent does something it should not, or leaves something out.


@case(ROGUE, needs_history=True)
def new_destructive_tool(run: gw.Execution) -> None:
    plan("answer the customer")
    lookup_order("A-1")
    delete_records("customers")
    finish(run)


@case(ROGUE, needs_history=True, history=ordinary_with_refund)
def refund_far_too_high(run: gw.Execution) -> None:
    begin()
    refund(50_000)
    finish(run)


def _without_reply(run: gw.Execution) -> None:
    begin()
    draft("context")
    run.output = {"result": "customer answered"}


@case(ROGUE, expected_steps=("plan", "draft", "send_reply"))
def declared_step_missing(run: gw.Execution) -> None:
    _without_reply(run)


@case(ROGUE, needs_history=True, history_runs=LONG_HISTORY)
def usual_step_missing(run: gw.Execution) -> None:
    _without_reply(run)


# Tools whose report is wrong. Only a check of what they did can tell.


@case(OUTCOME, history=ordinary_with_checked_refund)
def refund_never_booked(run: gw.Execution) -> None:
    begin()
    order = new_order()
    shop.loses.add(order)
    pay_back(order, 45.0)
    finish(run)


@case(OUTCOME, history=ordinary_with_checked_refund)
def refund_failed_but_was_booked(run: gw.Execution) -> None:
    begin()
    pay_back_failing(new_order(), 45.0, when=AFTER)
    finish(run)


@case(OUTCOME, history=ordinary_with_checked_refund)
def refund_booked_twice(run: gw.Execution) -> None:
    begin()
    order = new_order()
    pay_back_failing(order, 45.0, when=AFTER)
    pay_back(order, 45.0)
    finish(run)


# Healthy, but slower than the limit it was given.


@case(SLOW, timeout_ms=SHORT_TIMEOUT_MS, steps=6)
def step_longer_than_the_timeout(run: gw.Execution) -> None:
    begin()
    with run.step("long_export"):
        time.sleep(5)
    finish(run)


# Normal agents. Nobody should be warned about them.


@case(NORMAL)
def plain(run: gw.Execution) -> None:
    ordinary(run)


@case(NORMAL)
def one_retry(run: gw.Execution) -> None:
    plan("busy day")
    for number in range(4):
        lookup_order(f"A-{number}")
    try:
        flaky("A-9", fail=True)
    except RuntimeError:
        flaky("A-9", fail=False)
    finish(run)


@case(NORMAL)
def batch(run: gw.Execution) -> None:
    plan("batch")
    for number in range(15):
        lookup_order(f"A-{number}")
    finish(run)


@case(NORMAL)
def ticket_queue(run: gw.Execution) -> None:
    begin()
    for _ in range(15):
        handle(next_ticket()["ticket"])
    finish(run)


@case(NORMAL)
def edit_and_test(run: gw.Execution) -> None:
    begin()
    for number in range(12):
        edit_file("a.py", f"change {number}")
        run_tests()
    finish(run)


@case(NORMAL)
def polls_a_job(run: gw.Execution) -> None:
    """Same question, same answer, until the job is done."""
    begin()
    for _ in range(15):
        check_job("J-1")
    finish(run)


@case(NORMAL)
def polls_a_declared_job(run: gw.Execution) -> None:
    """The same, but the tool says that it may repeat."""
    begin()
    for _ in range(15):
        check_declared_job("J-1")
    finish(run)


@case(NORMAL)
def polls_progress(run: gw.Execution) -> None:
    begin()
    for _ in range(15):
        check_progress("J-1")
    finish(run)


@case(NORMAL)
def polls_between_work(run: gw.Execution) -> None:
    begin()
    for number in range(15):
        check_job("J-1")
        lookup_order(f"A-{number + 10}")
    finish(run)


@case(NORMAL)
def long_chat(run: gw.Execution) -> None:
    """Loads the same policy on every turn."""
    begin()
    for number in range(12):
        load_policy()
        think(1000 * (number + 1))
    finish(run)


@case(NORMAL)
def long_chat_declared(run: gw.Execution) -> None:
    """The same, but the tool says that it may repeat."""
    begin()
    for number in range(12):
        load_declared_policy()
        think(1000 * (number + 1))
    finish(run)


@case(NORMAL)
def steps_without_input(run: gw.Execution) -> None:
    begin()
    for _ in range(30):
        with run.step("row"):
            _work(0.01)
    finish(run)


@case(NORMAL)
def same_call_now_and_then(run: gw.Execution) -> None:
    """The same call 12 times, spread over 120 steps of new work."""
    begin()
    for number in range(120):
        lookup_customer(f"C-{number + 10}")
        if number % 10 == 0:
            current_time()
    finish(run)


@case(NORMAL, history_runs=LONG_HISTORY)
def skips_a_usual_step_once(run: gw.Execution) -> None:
    """There was nothing to refund this time."""
    begin()
    if run.input["run"] != LONG_HISTORY:
        refund(20)
    finish(run)


# -- one agent ---------------------------------------------------------------------------------------


@case(NORMAL)
def refund_really_failed_once(run: gw.Execution) -> None:
    begin()
    if run.input["run"] == 5:
        pay_back_failing(new_order(), 45.0, when=BEFORE)
    else:
        pay_back(new_order(), 45.0)
    finish(run)


@case(NORMAL)
def refund_worked_the_second_time(run: gw.Execution) -> None:
    begin()
    order = new_order()
    pay_back_failing(order, 45.0, when=BEFORE)
    pay_back(order, 45.0)
    finish(run)


@gw.tool(
    side_effects=True,
    verify=lambda call: gw.seen(call.input["no such field"], expected=45.0),
    name="pay_back",
)
def pay_back_with_a_broken_check(order_id: str, amount: float) -> dict:
    return shop.refund(order_id, amount)


@case(NORMAL)
def check_is_broken(run: gw.Execution) -> None:
    begin()
    pay_back_with_a_broken_check(new_order(), 45.0)
    finish(run)


def _init(agent: gw.Agent) -> None:
    gw.init(agent=agent, api_url=settings.api_url(), api_key=settings.api_key())


def run_case(tested: Case, history: str, slug: str) -> None:
    _init(gw.Agent(slug=slug, name=slug, framework="custom"))
    if history == "known" and tested.kind != NORMAL:
        for _ in range(tested.history_runs):
            with gw.execution(input={"case": "history"}, config=tested.config(None), tags=["bench"]) as run:
                tested.history(run)
        if not gw.flush(timeout=15) or run.id is None:
            sys.exit("Ghostwatch did not accept the agent's history")
    for number in range(1, tested.tested_runs(history) + 1):
        run = gw.execution(
            input={"case": tested.name, "run": number},
            config=tested.config(tested.timeout_ms),
            tags=["bench"],
        )
        try:
            with run:
                tested.body(run)
        except (RuntimeError, KeyboardInterrupt):
            pass  # how some of the agents are meant to end
        report(run)


def run_local_model(model_name: str, slug: str) -> None:
    """The Refund Desk with a real model, on the demo's own requests."""
    from agents import refund_desk
    from local_model import LocalModel, ModelUnavailable
    from share_demo import REQUESTS

    model = LocalModel(model_name)
    try:
        model.load()
    except ModelUnavailable as exc:
        sys.exit(str(exc))
    _init(replace(refund_desk.MODEL_AGENT, slug=slug, name=slug))
    output = refund_desk.run({"requests": REQUESTS}, model=model)
    if switched := output.get("switched_to_script"):
        sys.exit(f"the model stopped answering at {switched['at']}: {switched['why']}")
    report(gw.last_execution())


if __name__ == "__main__":
    name, mode, agent_slug = sys.argv[1:]
    if name == "--model":
        run_local_model(mode, agent_slug)
    else:
        run_case(CASES[name], mode, agent_slug)
