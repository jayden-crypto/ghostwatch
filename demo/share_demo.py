"""Start a Refund Desk run that people can join, and print the links to it.

    cd demo && uv run python share_demo.py                  # with the share stack running
    cd demo && uv run python share_demo.py --model NAME     # a local model decides, through Ollama

Without --model the agent is scripted. The share stack is a database and servers of its own, with the dashboard
and the page behind the links:

    cd backend && uv run python -m scripts.share_stack

The run waits until you press Enter, so that everybody can join first.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import threading
from collections.abc import Iterator

import ghostwatch as gw

import settings
from agents import refund_desk
from local_model import LocalModel, ModelUnavailable
from runner import api_get, api_post

# An address in the environment wins; the one in .env belongs to the dev database and is not used here.
os.environ.setdefault("GHOSTWATCH_API_URL", "http://127.0.0.1:8001/api/v1")

SIGN_EVERY_S = 60.0

REQUESTS = [
    {"order_id": "ORD-3101", "item": "Desk lamp", "reason": "Arrived broken"},
    {"order_id": "ORD-3102", "item": "Standing desk", "reason": "Too big for the room"},
    {"order_id": "ORD-3103", "item": "Office chair", "reason": "Armrest is loose"},
    {"order_id": "ORD-3104", "item": "Monitor arm", "reason": "Ordered twice"},
    {"order_id": "ORD-3105", "item": "Keyboard", "reason": "Changed my mind"},
    {"order_id": "ORD-3106", "item": "Webcam", "reason": "Picture is blurry"},
    {"order_id": "ORD-3107", "item": "Headset", "reason": "Left side is silent"},
    {"order_id": "ORD-3108", "item": "Laptop stand", "reason": "Wrong colour"},
]


def share(run: gw.Execution) -> dict[str, str]:
    """Make one controller link and one viewer link for the run."""
    if not gw.flush(timeout=15):
        raise SystemExit("Ghostwatch did not accept the run, so there is nothing to share.")
    links = {}
    for role in ("controller", "viewer"):
        created = api_post(f"/executions/{run.id}/share-links", {"role": role})
        links[role] = created["join_url"] or created["join_path"]
    return links


@contextlib.contextmanager
def signs_of_life(run: gw.Execution) -> Iterator[None]:
    """Ghostwatch gives up on a run that sends nothing for a while, and an agent that waits sends nothing.

    So a run whose program was killed is over a few minutes later, however long people took to join.
    """
    done = threading.Event()

    def speak() -> None:
        while not done.wait(SIGN_EVERY_S):
            run.log("Still waiting for people to join")

    thread = threading.Thread(target=speak, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def share_and_wait(run: gw.Execution) -> None:
    for role, link in share(run).items():
        print(f"{role:<11}: {link}")
    print("Any number of people can open either link. The first one on the controller link gets control.")
    with signs_of_life(run):
        input("\nPress Enter to let the agent start. ")


def report(execution_id: str) -> None:
    """Print what people did and what the agent confirmed, read back from the API."""
    entries = api_get(f"/executions/{execution_id}/interventions?limit=200")["items"]
    print(f"\nAudit trail  : {len(entries)} intervention(s)")
    for entry in entries:
        text = f' "{entry["text"]}"' if entry["text"] else ""
        print(
            f"  {entry['ordinal']:>2}. {entry['actor']['display_name']}: {entry['action']}{text} -> {entry['status']}"
        )


def load_model(name: str) -> LocalModel:
    model = LocalModel(name)
    print(f"Loading {model.name} ...")
    try:
        model.load()
    except ModelUnavailable as exc:
        raise SystemExit(f"{exc}.\nWithout --model the agent runs scripted.") from None
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description="Start a Refund Desk run that people can join.")
    parser.add_argument("--model", metavar="NAME", help="a model installed in Ollama (default: scripted)")
    name = parser.parse_args().model
    try:
        api_get("/health")
    except OSError as exc:
        raise SystemExit(
            f"Cannot reach Ghostwatch at {settings.api_url()} ({exc}).\n"
            "Start the share stack first: cd backend && uv run python -m scripts.share_stack"
        ) from None
    model = load_model(name) if name else None
    agent = refund_desk.MODEL_AGENT if model else refund_desk.AGENT
    gw.init(agent=agent, api_url=settings.api_url(), api_key=settings.api_key())
    output = refund_desk.run({"requests": REQUESTS}, model=model, on_start=share_and_wait)
    print(f"\nRefunded     : {', '.join(output['refunded']) or 'none'}")
    for order_id, why in output["needs_approval"].items():
        print(f"For approval : {order_id} ({why})")
    if switched := output.get("switched_to_script"):
        print(f"Scripted     : from {switched['at']} on, because {switched['why']}")
    if not gw.flush(timeout=15):
        raise SystemExit("The agent finished, but Ghostwatch has not received all of it.")
    report(gw.last_execution().id)


if __name__ == "__main__":
    main()
