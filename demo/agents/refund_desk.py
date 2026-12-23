"""Refund Desk: works through refund requests while people can watch, pause and instruct it.

For each request: look_up_order -> assess_request -> read_instructions -> issue_refund or
ask_for_approval.

The agent is scripted and does not understand text. It never pretends to: once a person has sent an
instruction, it pays no further refund in this run and leaves each one for approval, quoting what it
was told.
"""

from __future__ import annotations

from collections.abc import Callable

import ghostwatch as gw

from fake_services.llm import MODEL, FakeLLM
from fake_services.orders_api import OrdersApi

AGENT = gw.Agent(
    slug="refund-desk",
    name="Refund Desk",
    description="Checks refund requests and pays the ones within policy. People can steer it live.",
    framework="custom",
)
CONFIG = {
    "model": MODEL,
    "params": {"max_amount": 200, "max_days": 30},
    "expected_steps": ["look_up_order", "assess_request", "read_instructions"],
    "timeout_ms": 900_000,  # it may wait a while for people to join
}

orders = OrdersApi()
llm = FakeLLM(latency=1.2)


@gw.tool(side_effects=False)
def look_up_order(order_id: str) -> dict:
    return orders.get(order_id)


@gw.llm_call(model=MODEL)
def assess_request(reason: str, order: dict) -> dict:
    policy = CONFIG["params"]
    if order["amount"] > policy["max_amount"]:
        verdict = f"over the {policy['max_amount']} limit"
    elif order["delivered_days_ago"] > policy["max_days"]:
        verdict = f"delivered more than {policy['max_days']} days ago"
    else:
        verdict = "within policy"
    return llm.complete(
        f"Is this refund within policy?\nPolicy: {policy}\nOrder: {order}\nReason: {reason}", reply=verdict
    )


@gw.tool(side_effects=True)  # pays money: never runs while a pause is unresolved
def issue_refund(order_id: str, amount: float) -> dict:
    return orders.refund(order_id, amount)


def run(input: dict, *, on_start: Callable[[gw.Execution], None] | None = None) -> dict:
    """Handle every request in `input`. `on_start` is called with the open run before any work."""
    refunded: list[str] = []
    needs_approval: dict[str, str] = {}  # order -> why
    instructions: list[str] = []
    with gw.execution(input=input, config=CONFIG, tags=["demo"], controllable=True) as run:
        if on_start is not None:
            on_start(run)
        for request in input["requests"]:
            order_id = request["order_id"]
            order = look_up_order(order_id)
            verdict = assess_request(request["reason"], order)["text"]
            # Asked right before acting, inside a step of its own: a pause holds the agent here, so
            # what people write during the pause is read before the refund and not after it.
            with run.step("read_instructions") as step:
                new = run.instructions()
                instructions += new
                step.output = {"new": new, "all": list(instructions)}

            why = None if verdict == "within policy" else verdict
            if instructions:
                why = "instructed: " + " / ".join(f'"{text}"' for text in instructions)
            if why is None:
                try:
                    issue_refund(order_id, order["amount"])
                    refunded.append(order_id)
                except gw.SideEffectBlocked as exc:
                    why = str(exc)
            if why is not None:
                with run.step("ask_for_approval", input={"order_id": order_id}) as step:
                    needs_approval[order_id] = why
                    step.output = {"why": why}
        run.output = {"refunded": refunded, "needs_approval": needs_approval}
    return run.output
