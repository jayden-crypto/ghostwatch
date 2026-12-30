"""`@gw.tool(limits=[...])`: a call over its limit is recorded as such, and with `enforce` it doesn't run."""

from __future__ import annotations

import asyncio
import logging
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest

import ghostwatch as gw
from tests.conftest import StubApi, wait_for, wait_until_open
from tests.test_replay import claim, failure, recorded, replay

paid: list[Any] = []


@gw.tool(limits=[gw.max_value("amount", 200, mode="enforce")])
def refund(amount: Any = None) -> dict:
    paid.append(amount)
    return {"ok": True}


@gw.tool(limits=[gw.max_value("amount", 200)])
def watched(amount: Any = None) -> dict:
    paid.append(amount)
    return {"ok": True}


@pytest.fixture(autouse=True)
def nothing_paid() -> None:
    paid.clear()


def steps(api: StubApi) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(started, ended) payloads of every step."""
    gw.flush()
    events = [event for event in api.events() if event["type"].startswith("step.")]
    ends = {e["payload"]["step_id"]: e["payload"] for e in events if e["type"] != "step.started"}
    return [(e["payload"], ends[e["payload"]["step_id"]]) for e in events if e["type"] == "step.started"]


def test_a_call_over_an_enforced_limit_does_not_run(sdk: StubApi) -> None:
    with gw.execution():
        refund(200)
        with pytest.raises(gw.ToolLimitExceeded) as stopped:
            refund(50_000)
    assert paid == [200]
    assert str(stopped.value) == "refund was not run: amount is 50000, and its limit is 200"
    assert stopped.value.tool_name == "refund"
    (within, _), (over, end) = steps(sdk)
    assert "limit" not in within["metadata"]
    assert over["metadata"]["limit"] == stopped.value.limit
    assert over["metadata"]["limit"] == {
        "kind": "max_value", "field": "amount", "limit": 200, "value": 50_000, "mode": "enforce", "reason": "over",
    }  # fmt: skip
    assert end["error"]["type"] == "ToolLimitExceeded"


def test_a_new_limit_only_observes(sdk: StubApi) -> None:
    with gw.execution():
        assert watched(201) == {"ok": True}
    assert paid == [201]
    ((started, ended),) = steps(sdk)
    assert started["metadata"]["limit"]["mode"] == "observe"
    assert "error" not in ended


@pytest.mark.parametrize(
    "amount", [None, "50", "a lot", True, float("nan"), Decimal("NaN"), Decimal("sNaN"), [1], {"amount": 1}]
)
def test_a_value_that_is_not_a_number_is_stopped_as_well(sdk: StubApi, amount: Any) -> None:
    with gw.execution(), pytest.raises(gw.ToolLimitExceeded, match="has to be a number"):
        refund(amount)
    assert paid == []
    ((started, _),) = steps(sdk)
    assert started["metadata"]["limit"]["reason"] == "unreadable"


@pytest.mark.parametrize(
    ("amount", "runs"),
    [
        (200.0, True), (Decimal("200.00"), True), (Fraction(400, 2), True), (-5, True), (0, True),
        (200.01, False), (Decimal("200.01"), False), (Fraction(401, 2), False), (float("inf"), False), (10**400, False),
    ],
)  # fmt: skip
def test_every_kind_of_number(sdk: StubApi, amount: Any, runs: bool) -> None:
    with gw.execution():
        try:
            refund(amount)
        except gw.ToolLimitExceeded:
            assert not runs
    assert bool(paid) is runs
    assert len(steps(sdk)) == 1


def test_a_number_that_fails_when_it_is_compared_does_not_disturb_the_agent(sdk: StubApi) -> None:
    class Odd(float):
        def __gt__(self, other: object) -> bool:
            raise RuntimeError("no")

    @gw.tool(limits=[gw.max_value("amount", 200)])
    def pay(amount: Any) -> int:
        return 1

    with gw.execution():
        assert pay(Odd(1)) == 1
    ((started, _),) = steps(sdk)
    assert started["metadata"]["limit"]["reason"] == "unreadable"


class OtherReal(Fraction):
    """A number type that isn't a float, as numpy's are, and that is not a number at the moment."""

    def __eq__(self, other: object) -> bool:
        return False

    def __gt__(self, other: object) -> bool:
        return False

    __hash__ = Fraction.__hash__


def test_no_kind_of_nan_gets_past_the_limit(sdk: StubApi) -> None:
    with gw.execution(), pytest.raises(gw.ToolLimitExceeded, match="has to be a number"):
        refund(OtherReal(1))
    assert paid == []


@pytest.mark.parametrize("amount", [10**5000, -(10**5000), Fraction(10**400, 3)], ids=["high", "low", "part"])
def test_a_number_too_large_to_be_shown(sdk: StubApi, amount: Any) -> None:
    with gw.execution():
        assert watched(amount) == {"ok": True}  # it only observes, so it never disturbs the agent
        if amount > 0:
            with pytest.raises(gw.ToolLimitExceeded):
                refund(amount)
    assert paid == [amount]
    assert len(steps(sdk)) == (2 if amount > 0 else 1)


def test_a_limit_too_large_to_be_shown(sdk: StubApi) -> None:
    @gw.tool(limits=[gw.max_value("amount", 10**5000)])
    def pay(amount: Any) -> int:
        return 1

    with gw.execution():
        assert pay(10**5001) == pay("a lot") == 1


def test_a_stopped_call_is_neither_a_failure_nor_an_attempt(sdk: StubApi) -> None:
    with gw.execution():
        for amount in (500, 500, 5):
            try:
                refund(amount)
            except gw.ToolLimitExceeded:
                continue
    assert [started["attempt"] for started, _ in steps(sdk)] == [1, 1, 1]


def test_a_limit_holds_without_a_run_and_without_ghostwatch(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(gw.ToolLimitExceeded):
        refund(500)
    with gw.execution(), pytest.raises(gw.ToolLimitExceeded):
        refund(500)
    with caplog.at_level(logging.WARNING, logger="ghostwatch"):
        assert watched(500) == watched(500) == {"ok": True}
    assert paid == [500, 500]
    assert [r.message for r in caplog.records if "limit" in r.message] == [
        "Ghostwatch: watched ran outside a run, although amount is 500, and its limit is 200"
    ]


def test_arguments_that_only_exist_as_keywords_and_those_that_do_not_fit(sdk: StubApi) -> None:
    @gw.tool(limits=[gw.max_value("amount", 200, mode="enforce")])
    def pay(order: str, **details: Any) -> None:
        paid.append(details)

    with gw.execution():
        pay("A", amount=5)
        for call in (lambda: pay("A", amount=500), lambda: pay("A"), lambda: pay()):
            with pytest.raises(gw.ToolLimitExceeded):
                call()
    assert paid == [{"amount": 5}]


def test_an_async_tool(sdk: StubApi) -> None:
    @gw.tool(limits=[gw.max_value("amount", 200, mode="enforce")])
    async def pay(amount: float) -> None:
        paid.append(amount)

    async def agent() -> None:
        with gw.execution():
            await pay(5)
            with pytest.raises(gw.ToolLimitExceeded):
                await pay(500)

    asyncio.run(agent())
    assert paid == [5]


def test_a_limit_that_could_never_work_is_refused_when_it_is_declared() -> None:
    with pytest.raises(ValueError, match="amuont"):
        gw.tool(limits=[gw.max_value("amuont", 200)])(lambda amount: None)
    for limit in ("200", None, True, float("nan")):
        with pytest.raises(ValueError, match="limit"):
            gw.max_value("amount", limit)
    with pytest.raises(ValueError, match="mode"):
        gw.max_value("amount", 200, mode="block")
    with pytest.raises(TypeError, match="limits"):
        gw.tool(limits=[200])(lambda amount: None)
    with pytest.raises(TypeError, match="limits"):
        gw.tool(limits=gw.max_value("amount", 200))(lambda amount: None)


@pytest.mark.parametrize("expired", [False, True])
def test_a_pause_comes_before_the_limit(sdk: StubApi, expired: bool) -> None:
    errors = []

    def agent() -> None:
        with gw.execution(controllable=True, max_pause_s=0.2 if expired else 30) as run:
            wait_until_open(run)
            sdk.command("pause")
            polls = sdk.polls
            assert wait_for(lambda: sdk.polls > polls + 1)
            if not expired:
                sdk.command("resume")
            try:
                refund(500)
            except (gw.SideEffectBlocked, gw.ToolLimitExceeded) as exc:
                errors.append(type(exc))

    agent()
    assert errors == [gw.SideEffectBlocked if expired else gw.ToolLimitExceeded]
    ((started, _),) = steps(sdk)
    assert started["metadata"]["limit"]["reason"] == "over"
    assert paid == []


# -- replays --------------------------------------------------------------------------------------


def outcomes_in_a_replay(sdk: StubApi, calls: list[dict], tool: Any, amounts: list[Any]) -> list[tuple]:
    def agent(input: Any) -> None:
        with gw.execution(input=input):
            for amount in amounts:
                try:
                    tool(amount)
                except (gw.ToolLimitExceeded, gw.SandboxRecordingMissing):
                    continue

    replay(sdk, claim(calls), agent)
    return [
        (s["metadata"]["replay_source"], "limit" in s["metadata"], e.get("error", {}).get("type"))
        for s, e in steps(sdk)
    ]


def call_of(tool: str, amount: Any, **result: Any) -> dict:
    return {**recorded(tool, {"ok": True}, **result), "input": {"amount": amount}}


def test_a_limit_also_stops_a_recorded_call(sdk: StubApi) -> None:
    calls = [call_of("refund", 50_000), {**call_of("refund", 5), "occurrence": 2}]
    assert outcomes_in_a_replay(sdk, calls, refund, [50_000, 5]) == [
        ("blocked", True, "ToolLimitExceeded"),
        ("recorded", False, None),
    ]
    assert paid == []


def test_an_observed_limit_leaves_a_replay_as_it_is(sdk: StubApi) -> None:
    assert outcomes_in_a_replay(sdk, [call_of("watched", 50_000)], watched, [50_000]) == [
        ("recorded", True, None)
    ]


def test_a_call_that_a_limit_stopped_in_the_original_run_is_stopped_again(sdk: StubApi) -> None:
    """The recording has nothing else to give. The agent still catches the error as its own class."""
    stopped = call_of("watched", 500, error=failure("ToolLimitExceeded", "watched was not run"))
    assert outcomes_in_a_replay(sdk, [stopped], watched, [500]) == [("recorded", True, "ToolLimitExceeded")]
