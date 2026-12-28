"""demo/detection_bench.py against the real API.

These tests check that the bench reports what happened. They don't check how good the detection is: that is
what the bench itself is for.
"""

import importlib
from types import SimpleNamespace

import pytest

from app.config import REPO_ROOT, get_settings


@pytest.fixture
def bench(live_api: str, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The bench's modules, configured to talk to the test server."""
    monkeypatch.syspath_prepend(str(REPO_ROOT / "demo"))
    monkeypatch.setenv("GHOSTWATCH_API_URL", live_api)
    monkeypatch.setenv("GHOSTWATCH_API_KEY", get_settings().ghostwatch_api_key)
    return SimpleNamespace(
        main=importlib.import_module("detection_bench"), agents=importlib.import_module("bench_agents")
    )


def test_it_tells_a_failing_agent_from_a_normal_one(
    bench: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench.main.main(["--only", "tool_fails_agent_goes_on", "plain"]) == 0
    lines = [line.replace(",", "").split() for line in capsys.readouterr().out.splitlines()]
    verdicts = {line[1]: line[2:] for line in lines if line[:1] == ["tool_fails_agent_goes_on"]}
    assert {history: len(runs) for history, runs in verdicts.items()} == {"new": 1, "known": 3}
    # Whether a sweep sees it before it is over is a matter of milliseconds.
    assert {verdict for runs in verdicts.values() for verdict in runs} <= {"live", "late"}
    assert ["plain", "0", "of", "7", "runs", "flagged", "up", "to", "5", "steps"] in lines


def test_a_hang_is_caught_while_the_agent_still_hangs(bench: SimpleNamespace) -> None:
    case = bench.agents.CASES["hangs_in_a_step"]
    [run] = bench.main.measure(case, "new").runs
    assert run.trace["execution"]["status"] == "timed_out"
    assert run.verdict(case.kind) == "live"
    assert run.confirmed["signature"] == "timeout_in_step"


def test_an_agent_that_breaks_gives_no_result(
    bench: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Otherwise a broken test agent would count as one that Ghostwatch missed."""
    monkeypatch.setenv("GHOSTWATCH_API_KEY", "not-the-key")
    assert bench.main.main(["--only", "same_call_6_times"]) == 1
    out = capsys.readouterr().out
    assert "NO RESULT for same_call_6_times (new): Ghostwatch did not accept its runs" in out
    assert "NO RESULT for same_call_6_times (known): Ghostwatch did not accept the agent's history" in out
    assert "not recorded" not in out


def test_it_needs_a_backend_that_was_named_on_purpose(
    bench: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GHOSTWATCH_API_URL")
    with pytest.raises(SystemExit, match="Set GHOSTWATCH_API_URL"):
        bench.main.main(["--only", "plain"])


def test_it_refuses_a_backend_whose_investigations_cost_money(
    bench: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench.main, "require_api", lambda: None)
    monkeypatch.setattr(bench.main, "api_get", lambda path: {"llm_provider": "fable"})
    with pytest.raises(SystemExit, match="LLM_PROVIDER=rule_based"):
        bench.main.main(["--only", "plain"])
