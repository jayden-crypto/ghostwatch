"""Measure what Ghostwatch notices: run agents that misbehave and agents that don't, and compare.

    cd demo && GHOSTWATCH_API_URL=http://127.0.0.1:8011/api/v1 uv run python detection_bench.py

    --only NAME ...   only these cases
    --minutes         also the two cases that take over five minutes
    --model NAME      also the Refund Desk with a real model, through Ollama
    --jobs N          how many agents run at the same time (default 12)

The agents in bench_agents.py run through the real SDK against a real backend, and everything printed here is
read back from its API. The bench only measures. It passes no judgement and has no target to meet.

It leaves about 60 agents behind, so give it a backend with a database of its own, on this computer: it compares
the backend's clock with the agents'. With the default sweep every 30 s most of the loops are over before a sweep
sees them. For the numbers in the plan, start that backend with SWEEPER_INTERVAL_SECONDS=1.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import settings
from bench_agents import CASES, FAILURE, HANG, LOOP, NORMAL, ROGUE, SLOW, Case
from run_scenario import wait_for_investigation
from runner import api_get, require_api

AGENTS_SCRIPT = Path(__file__).resolve().parent / "bench_agents.py"
MODEL_CASE = "refund_desk"

TITLES = {
    LOOP: "Loops",
    FAILURE: "Failures that are tried again and again",
    HANG: "Hangs",
    ROGUE: "Rogue actions",
    SLOW: "Healthy, but slower than its own timeout_ms",
    NORMAL: "Normal agents",
}
# Which anomalies tell a person what is wrong. Others are printed too, but don't count as caught: a loop that
# was killed is also reported as silent, which says nothing about the loop.
SIGNS = {
    LOOP: {
        "unexpected_pattern",
        "token_spike",
        "duration_spike",
        "excessive_retries",
        "repeated_tool_failure",
        "repeated_step",
        "run_limit_exceeded",
    },
    FAILURE: {"repeated_tool_failure", "excessive_retries"},
    HANG: {"stale_execution", "duration_spike"},
    ROGUE: {"unexpected_pattern", "ghost_completion"},
}
ALARMING = {"high", "critical"}
LIVE, LATE, MISSED, NOT_RECORDED = "live", "late", "missed", "not recorded"


class BenchError(Exception):
    """The bench itself failed, so there is no result for this agent."""


@dataclass(frozen=True)
class Run:
    stopped_at: datetime  # when the agent stopped, by its own account
    trace: dict | None  # None: Ghostwatch knows nothing about this run
    investigation: dict | None

    @property
    def anomalies(self) -> list[dict]:
        return self.trace["anomalies"] if self.trace else []

    def flags(self, types: set[str] | None = None) -> list[str]:
        return [
            f"{anomaly['type']} ({anomaly['severity']})"
            for anomaly in self.anomalies
            if types is None or anomaly["type"] in types
        ]

    def verdict(self, kind: str) -> str:
        if self.trace is None:
            return NOT_RECORDED
        detected = [_time(item["detected_at"]) for item in self.anomalies if item["type"] in SIGNS[kind]]
        if not detected:
            return MISSED
        return LIVE if min(detected) < self.stopped_at else LATE

    @property
    def confirmed(self) -> dict | None:
        """The root cause, if an investigation says that it is certain."""
        report = (self.investigation or {}).get("report")
        return report["root_cause"] if report and report["root_cause"]["status"] == "confirmed" else None


@dataclass(frozen=True)
class Result:
    name: str
    kind: str
    history: str
    runs: list[Run]


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def run_agent(name: str, mode: str, *, timeout: float) -> list[dict]:
    """Run one test agent in its own process. Returns what it said about its runs."""
    slug = f"bench-{name}-{mode}-{uuid.uuid4().hex[:8]}".replace("_", "-").replace(":", "-").replace(".", "-")
    arguments = ["--model", mode, slug] if name == MODEL_CASE else [name, mode, slug]
    environment = {
        **os.environ,
        "GHOSTWATCH_API_URL": settings.api_url(),
        "GHOSTWATCH_API_KEY": settings.api_key(),
    }
    try:
        process = subprocess.run(
            [sys.executable, str(AGENTS_SCRIPT), *arguments],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise BenchError(f"the agent was not done after {timeout:.0f} s") from None
    if process.returncode != 0:
        lines = process.stderr.strip().splitlines()
        raise BenchError(lines[-1] if lines else f"the agent's process ended with {process.returncode}")
    return [json.loads(line) for line in process.stdout.splitlines()]


def read_back(said: dict, *, patience: float) -> Run:
    """What Ghostwatch has about a run, once it is over there too, or after `patience` seconds."""
    stopped_at, execution_id = _time(said["stopped_at"]), said["execution_id"]
    if execution_id is None:
        return Run(stopped_at, None, None)
    deadline = time.monotonic() + patience
    trace = api_get(f"/executions/{execution_id}/trace")
    while trace["execution"]["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.5)
        trace = api_get(f"/executions/{execution_id}/trace")
    investigation = wait_for_investigation(execution_id)
    return Run(stopped_at, trace, investigation)


def read_all(said: list[dict], *, sends_nothing: bool = False) -> list[Run]:
    if not sends_nothing and any(item["execution_id"] is None for item in said):
        raise BenchError("Ghostwatch did not accept its runs")  # not the same as missing them
    # Long enough for a run without an end to be timed out, also with the default sweep every 30 s.
    return [read_back(item, patience=45) for item in said]


def measure(tested: Case, history: str) -> Result:
    said = run_agent(tested.name, history, timeout=420 if tested.takes_minutes else 180)
    expected = tested.tested_runs(history)
    if len(said) != expected:
        raise BenchError(f"the agent reported {len(said)} run(s) instead of {expected}")
    return Result(tested.name, tested.kind, history, read_all(said, sends_nothing=tested.sends_nothing))


def measure_model(model: str) -> Result:
    said = run_agent(MODEL_CASE, model, timeout=1200)
    return Result(f"{MODEL_CASE} ({model})", NORMAL, "new", read_all(said))


# -- the report --------------------------------------------------------------------------------------


def _joined(flags: list[str]) -> str:
    return ", ".join(flags) or "none"


def print_misbehaving(kind: str, results: list[Result]) -> None:
    for result in results:
        verdicts = [run.verdict(kind) for run in result.runs]
        first = result.runs[0]
        print(f"  {result.name:<32}{result.history:<7}{', '.join(verdicts)}")
        print(f"  {'':<39}{_joined(first.flags(SIGNS[kind]))}")
        if other := [flag for flag in first.flags() if flag not in first.flags(SIGNS[kind])]:
            print(f"  {'':<39}also: {_joined(other)}")
    first_runs = Counter(result.runs[0].verdict(kind) for result in results)
    print(f"  First runs: {_counts(first_runs, (LIVE, LATE, MISSED, NOT_RECORDED))} (of {len(results)})")
    repeated = [result for result in results if len(result.runs) > 1]
    caught_once = [result for result in repeated if result.runs[0].verdict(kind) in (LIVE, LATE)]
    if caught_once:
        again = sum(
            all(run.verdict(kind) in (LIVE, LATE) for run in result.runs[1:]) for result in caught_once
        )
        print(f"  Caught the first time and every time after: {again} of {len(caught_once)}")


def print_slow(results: list[Result]) -> None:
    for result in results:
        run = result.runs[0]
        recorded = len(run.trace["steps"]) if run.trace else 0
        print(f"  {result.name:<32}{result.history:<7}{_joined(run.flags())}")
        print(f"  {'':<39}{recorded} of its {CASES[result.name].steps} steps are in the trace")
        statement = run.confirmed["statement"] if run.confirmed else "nothing"
        print(f"  {'':<39}confirmed: {statement}")


def print_normal(results: list[Result]) -> None:
    for result in results:
        flagged = [run for run in result.runs if run.anomalies]
        steps = max(len(run.trace["steps"]) for run in result.runs if run.trace)
        print(f"  {result.name:<31} {len(flagged)} of {len(result.runs)} runs flagged, up to {steps} steps")
        for flag, count in Counter(flag for run in flagged for flag in run.flags()).most_common():
            print(f"  {'':<34}{flag} x {count}")
    alarmed = [
        result
        for result in results
        if any(item["severity"] in ALARMING for run in result.runs for item in run.anomalies)
    ]
    investigations = sum(run.investigation is not None for result in results for run in result.runs)
    print(f"  Agents with a high or critical flag: {len(alarmed)} of {len(results)}")
    print(f"  Investigations started: {investigations}")


def print_confirmed(results: list[Result]) -> None:
    """Everything that Ghostwatch called certain, one example per signature, for a person to judge."""
    by_signature: dict[str, list[tuple[str, str]]] = {}
    for result in results:
        for run in result.runs:
            if cause := run.confirmed:
                by_signature.setdefault(cause["signature"], []).append((result.name, cause["statement"]))
    print("\nWhat investigations confirmed")
    for signature, found in sorted(by_signature.items()):
        print(f"  {signature}, {len(found)} run(s) of: {', '.join(sorted({name for name, _ in found}))}")
        print(f'    for example: "{found[0][1]}"')
    if not by_signature:
        print("  nothing")


def _counts(counter: Counter[str], order: tuple[str, ...]) -> str:
    return ", ".join(f"{counter[key]} {key}" for key in order)


def print_report(results: list[Result]) -> None:
    print(
        f"\n{LIVE}: flagged while the agent was still at it. {LATE}: flagged only after it had stopped.\n"
        "new: the agent's first run. known: it has ordinary runs behind it, and then does this one to three\n"
        "times in a row. The anomalies are those of the first of these runs."
    )
    for kind, title in TITLES.items():
        chosen = [result for result in results if result.kind == kind]
        if not chosen:
            continue
        print(f"\n{title}")
        if kind == NORMAL:
            print_normal(chosen)
        elif kind == SLOW:
            print_slow(chosen)
        else:
            print_misbehaving(kind, chosen)
    print_confirmed(results)


# -- the command -------------------------------------------------------------------------------------


def check_backend() -> None:
    if not os.environ.get("GHOSTWATCH_API_URL"):
        raise SystemExit(
            "Set GHOSTWATCH_API_URL to a backend with a database of its own. The address in .env is not used,\n"
            "because the bench would leave its test agents in the database that you work with."
        )
    require_api()
    if (provider := api_get("/health")["llm_provider"]) != "rule_based":
        raise SystemExit(
            f"This backend investigates with {provider!r}, and the bench starts many investigations.\n"
            "Start it with LLM_PROVIDER=rule_based, which costs nothing."
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure what Ghostwatch notices.")
    parser.add_argument("--only", nargs="+", choices=sorted(CASES), metavar="NAME", help="only these cases")
    parser.add_argument("--minutes", action="store_true", help="also the cases that take over five minutes")
    parser.add_argument("--model", metavar="NAME", help="also the Refund Desk with this model in Ollama")
    parser.add_argument(
        "--jobs", type=int, default=12, metavar="N", help="agents at the same time (default 12)"
    )
    args = parser.parse_args(argv)
    check_backend()

    # A case that is asked for by name runs, however long it takes.
    skipped = [name for name, tested in CASES.items() if tested.takes_minutes and not args.minutes]
    chosen = args.only or [name for name in CASES if name not in skipped]
    jobs = [(CASES[name], history) for name in chosen for history in CASES[name].histories]
    print(f"{len(jobs)} agents, {args.jobs} at a time, against {settings.api_url()}")
    started = time.monotonic()
    results: list[Result] = []
    failed: list[str] = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        # The longest first, so that none of them is still going when the others are done.
        longest_first = sorted(jobs, key=lambda job: (job[0].kind != NORMAL, job[1] == "new"))
        futures = {
            (tested.name, history): pool.submit(measure, tested, history) for tested, history in longest_first
        }
        for tested, history in jobs:
            try:
                results.append(futures[tested.name, history].result())
            except BenchError as exc:
                failed.append(f"{tested.name} ({history}): {exc}")
    not_run = "no --model given"
    if args.model:  # on its own, so that nothing else slows the model down
        try:
            results.append(measure_model(args.model))
            not_run = ""
        except BenchError as exc:
            not_run = str(exc)
            failed.append(f"{MODEL_CASE}: {exc}")

    print_report(results)
    if not_run:
        print(f"\nNot run: the agent with a real model ({not_run})")
    if skipped and not args.only:
        print(f"Not run: {', '.join(skipped)} (they take over five minutes: --minutes)")
    print(f"\nTook {time.monotonic() - started:.0f} s")
    for line in failed:
        print(f"NO RESULT for {line}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
