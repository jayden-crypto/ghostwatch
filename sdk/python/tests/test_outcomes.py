"""`@gw.tool(verify=...)`: what a check saw is reported at the end of the run, before its terminal event."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from decimal import Decimal
from typing import Any

import pytest

import ghostwatch as gw
from ghostwatch import outcomes
from tests.conftest import StubApi
from tests.test_replay import claim, recorded, replay


class Bank:
    """Books refunds. `broken`: it raises after booking. `down`: it raises before. `loses`: it books nothing."""

    def __init__(self) -> None:
        self.booked: list[tuple[str, Any]] = []
        self.mode = "fine"

    def refund(self, order: str, amount: Any) -> dict:
        if self.mode == "down":
            raise ConnectionError("no connection")
        if self.mode != "loses":
            self.booked.append((order, amount))
        if self.mode == "broken":
            raise TimeoutError("no answer")
        return {"ok": True}

    def total(self, order: str) -> Any:
        return sum(amount for booked, amount in self.booked if booked == order)


bank = Bank()


def refund_is_booked(call: gw.CheckedCall) -> gw.Seen:
    return gw.seen(bank.total(call.input["order"]) or None, expected=call.input["amount"])


@gw.tool(verify=refund_is_booked)
def refund(order: str, amount: Any) -> dict:
    return bank.refund(order, amount)


@pytest.fixture(autouse=True)
def fresh_bank() -> None:
    bank.__init__()


def sent(api: StubApi) -> list[dict[str, Any]]:
    gw.flush()
    return api.events()


def checks(api: StubApi) -> list[dict[str, Any]]:
    return [event["payload"] for event in sent(api) if event["type"] == "outcome.checked"]


def attempt(mode: str, order: str = "A", amount: Any = 45) -> None:
    bank.mode = mode
    with contextlib.suppress(OSError):
        refund(order, amount)


def test_the_check_runs_after_the_agent_and_before_the_end_of_the_run(sdk: StubApi) -> None:
    with gw.execution() as run:
        attempt("fine")
        run.output = "done"
    events = sent(sdk)
    assert [event["type"] for event in events] == [
        "step.started", "step.completed", "outcome.checked", "execution.completed",
    ]  # fmt: skip
    assert events[2]["payload"] == {
        "step_id": events[0]["payload"]["step_id"],
        "check": "refund_is_booked",
        "answer": "seen",
        "expected": 45,
        "observed": 45,
    }


def test_what_was_lost_or_went_through_after_all(sdk: StubApi) -> None:
    with gw.execution():
        attempt("loses", "lost")
        attempt("broken", "went through")
        attempt("down", "failed")
    assert [(check["answer"], check.get("observed"), check["expected"]) for check in checks(sdk)] == [
        ("nothing", None, 45),
        ("seen", 45, 45),
        ("nothing", None, 45),
    ]


@pytest.mark.parametrize(
    ("modes", "checked", "observed"),
    [
        (["down", "fine"], 1, 45),
        (["broken", "fine"], 1, 90),  # paid twice
        (["fine", "down"], 0, 45),  # a second try that is refused says nothing about the first
        (["down", "broken"], 1, 45),
    ],
)
def test_of_calls_with_the_same_input_the_last_that_succeeded_is_checked(
    sdk: StubApi, modes: list[str], checked: int, observed: int
) -> None:
    with gw.execution():
        for mode in modes:
            attempt(mode)
    started = [event["payload"]["step_id"] for event in sent(sdk) if event["type"] == "step.started"]
    (check,) = checks(sdk)
    assert (check["step_id"], check["observed"]) == (started[checked], observed)


def test_a_failed_run_is_checked_too_and_ends_when_the_agent_did(
    sdk: StubApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(call: gw.CheckedCall) -> gw.Seen:
        time.sleep(0.3)
        return gw.seen(1, expected=1)

    @gw.tool(verify=slow)
    def pay() -> None: ...

    with pytest.raises(KeyError), gw.execution():
        pay()
        raise KeyError("results")
    events = {event["type"]: event for event in sent(sdk)}
    assert events["execution.failed"]["seq"] > events["outcome.checked"]["seq"]
    assert events["execution.failed"]["timestamp"] < events["outcome.checked"]["timestamp"]


def test_a_check_that_hangs_holds_the_end_up_for_a_limited_time(
    sdk: StubApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outcomes, "LIMIT_S", 0.3)
    release = threading.Event()

    def check(call: gw.CheckedCall) -> gw.Seen:
        if call.input["n"] == 2:
            release.wait(5)
        return gw.seen(1, expected=1)

    @gw.tool(verify=check)
    def pay(n: int) -> None: ...

    began = time.monotonic()
    with gw.execution():
        for n in (1, 2, 3):
            pay(n)
    assert time.monotonic() - began < 2
    release.set()  # its answer comes too late to count
    time.sleep(0.05)
    assert [(c["answer"], c.get("reason")) for c in checks(sdk)] == [
        ("seen", None), ("no_answer", "timeout"), ("no_answer", "not_run"),
    ]  # fmt: skip
    assert sent(sdk)[-1]["type"] == "execution.completed"


def test_a_broken_check_is_an_unknown_and_never_reaches_the_agent(sdk: StubApi) -> None:
    def forgets_to_return(call: gw.CheckedCall) -> None:
        gw.seen(None, expected=1)

    def exits(call: gw.CheckedCall) -> gw.Seen:
        raise SystemExit("no")

    def expects_nothing(call: gw.CheckedCall) -> gw.Seen:
        return gw.seen(1, expected=None)

    with gw.execution():
        for check in (forgets_to_return, exits, expects_nothing):
            gw.tool(verify=check, name=check.__name__)(lambda: None)()
    assert [(c["answer"], c["reason"], c["error"]["type"]) for c in checks(sdk)] == [
        ("no_answer", "error", "TypeError"),
        ("no_answer", "error", "SystemExit"),
        ("no_answer", "error", "ValueError"),
    ]


def test_ctrl_c_during_the_checks_still_ends_the_run(sdk: StubApi, monkeypatch: pytest.MonkeyPatch) -> None:
    class Interrupted(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            raise KeyboardInterrupt

    @gw.tool(verify=lambda call: time.sleep(0.2))
    def pay() -> None: ...

    with pytest.raises(KeyboardInterrupt), gw.execution():
        pay()
        monkeypatch.setattr(outcomes, "_Finished", Interrupted)
    assert [(c["check"], c["reason"]) for c in checks(sdk)] == [("<lambda>", "not_run")]
    assert sent(sdk)[-1]["type"] == "execution.completed"


def test_what_a_check_calls_is_recorded_nowhere(sdk: StubApi) -> None:
    @gw.tool(side_effects=False)
    def look_up(order: str) -> int:
        assert gw.current_execution() is None
        return 45

    @gw.tool(verify=lambda call: gw.seen(look_up("A"), expected=45))
    def pay() -> None: ...

    opened, close = threading.Event(), threading.Event()

    def other_run() -> None:
        with gw.execution():
            opened.set()
            close.wait(5)

    other = threading.Thread(target=other_run)  # a call without a run is taken to belong to the only open one
    other.start()
    opened.wait(5)
    with gw.execution():
        pay()
    close.set()
    other.join()
    names = [event["payload"]["name"] for event in sent(sdk) if event["type"] == "step.started"]
    assert names == ["pay"]
    assert [check["answer"] for check in checks(sdk)] == ["seen"]


def test_a_thread_that_a_check_starts_writes_into_no_other_run(sdk: StubApi) -> None:
    @gw.tool(side_effects=False)
    def look_up() -> int:
        return 45

    def check(call: gw.CheckedCall) -> gw.Seen:
        thread = threading.Thread(target=look_up)
        thread.start()
        thread.join()
        return gw.seen(45, expected=45)

    @gw.tool(verify=check)
    def pay() -> None: ...

    is_open, may_end = threading.Event(), threading.Event()

    def another_agent() -> None:
        with gw.execution():
            is_open.set()
            may_end.wait(10)
            thread = threading.Thread(target=look_up)  # its own thread, once nothing is checked any more
            thread.start()
            thread.join()

    other = threading.Thread(target=another_agent)
    other.start()
    assert is_open.wait(10)
    with gw.execution():
        pay()
    assert [e["payload"]["name"] for e in sent(sdk) if e["type"] == "step.started"] == ["pay"]
    may_end.set()
    other.join()
    assert [e["payload"]["name"] for e in sent(sdk) if e["type"] == "step.started"] == ["pay", "look_up"]


def test_the_check_gets_the_input_as_it_was_and_values_are_sent_as_numbers(sdk: StubApi) -> None:
    got = []

    def check(call: gw.CheckedCall) -> gw.Seen:
        got.append(call)
        return gw.seen(
            {"total": Decimal("45.00"), "ids": {"b", "a"}},
            expected={"total": Decimal("45.5"), "ids": ["a", "b"]},
        )

    @gw.tool(verify=check)
    def pay(order: dict, amount: Decimal = Decimal("45.5")) -> dict:
        order["lines"].clear()
        return {"id": 7}

    with gw.execution():
        pay({"lines": [1, 2]})
    assert got == [
        gw.CheckedCall(input={"order": {"lines": [1, 2]}, "amount": Decimal("45.5")}, output={"id": 7})
    ]
    (sent_check,) = checks(sdk)
    assert sent_check["observed"] == {"total": 45, "ids": ["a", "b"]}
    assert sent_check["expected"] == {"total": 45.5, "ids": ["a", "b"]}


def test_an_input_that_contains_itself_does_not_disturb_the_agent(sdk: StubApi) -> None:
    @gw.tool(verify=lambda call: gw.seen(len(call.input["order"]), expected=1))
    def pay(order: list) -> None: ...

    order: list = []
    order.append(order)
    with gw.execution():
        pay(order)
    assert [check["observed"] for check in checks(sdk)] == [1]


def test_async_tools_and_checks(sdk: StubApi) -> None:
    async def check(call: gw.CheckedCall) -> gw.Seen:
        await asyncio.sleep(0)
        return gw.seen(call.output, expected=1)

    @gw.tool(verify=check)
    async def pay() -> int:
        return 1

    async def agent() -> None:
        with gw.execution():
            await pay()

    asyncio.run(agent())
    assert [check["observed"] for check in checks(sdk)] == [1]


def test_nothing_is_checked_in_a_sandbox_replay(sdk: StubApi) -> None:
    @gw.tool(side_effects=False, verify=lambda call: gw.seen(1, expected=1))
    def look_up() -> int:
        return 1

    def handler(input: Any) -> None:
        with gw.execution(input=input):
            refund("A", 45)  # comes from the recording
            look_up()  # has no recording, and runs because it is safe

    replay(sdk, claim([recorded("refund", {"ok": True})]), handler)
    assert [event["type"] for event in sent(sdk)].count("step.completed") == 2, sent(sdk)
    assert checks(sdk) == [] and bank.booked == []


def test_without_ghostwatch_the_tool_just_runs() -> None:
    with gw.execution():
        attempt("fine")
    attempt("fine", "outside")
    assert len(bank.booked) == 2


def test_verify_has_to_be_a_function() -> None:
    with pytest.raises(TypeError, match="verify"):
        gw.tool(verify=True)(lambda: None)
