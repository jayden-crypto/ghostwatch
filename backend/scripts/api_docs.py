"""Regenerate docs/API.md, with every example captured from a running, seeded server.

Usage (from backend/):
    uv run python -m scripts.api_docs [base_url [share_base_url]]

The server should hold demo data (`cd demo && uv run python seed.py --all`), because the examples
show the schema-change failure and the ghost-completion run. A demo replay worker with the parser
fix must be running against the same server (`cd demo && uv run python replay.py worker --fixed`):
the replay example is a real replay of that failure, run by the demo agent's own code. The share
gateway must be running on the same database (`uv run uvicorn app.share_gateway:app --port 8002`).
The backtest example needs earlier runs of the Refund Desk (`cd demo && uv run python share_demo.py`).

The script makes a few real writes: it re-registers the research-assistant agent, records two
short executions, shares one of them and steers it, requests one sandbox replay, and acknowledges
one anomaly and then puts its status back.

Nothing in the generated examples is written by hand. Responses are shortened mechanically (see
`shorten`), and the tokens of share links and the local folder are left out. The document says so.
"""

import json
import re
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2

from app.config import REPO_ROOT, get_settings
from app.timeutil import format_timestamp

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000/api/v1"
SHARE_URL = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8002/api/v1"
DOCUMENTED_BASE_URL = "http://localhost:8000/api/v1"
DOCUMENTED_SHARE_URL = "http://localhost:8002/api/v1"
KEY = get_settings().ghostwatch_api_key
OUTPUT = REPO_ROOT / "docs" / "API.md"
MAX_STRING = 260
MAX_SCALARS = 8  # lists of plain values (step names, loc paths) are shown nearly whole

client = httpx2.Client(base_url=BASE_URL, timeout=30)
gateway = httpx2.Client(base_url=SHARE_URL, timeout=30)  # keeps its cookie, like a browser
second_browser = httpx2.Client(base_url=SHARE_URL, timeout=30)


def shorten(value: Any, keep: int) -> Any:
    """Lists of objects keep their first `keep` items plus a count of the rest; long strings are cut."""
    if isinstance(value, list):
        limit = keep if any(isinstance(item, dict) for item in value) else MAX_SCALARS
        kept = [shorten(item, keep) for item in value[:limit]]
        return kept + ([f"… {len(value) - limit} more"] if len(value) > limit else [])
    if isinstance(value, dict):
        return {key: shorten(item, keep) for key, item in value.items()}
    if isinstance(value, str):
        value = hide_folder(value)  # before cutting: a cut path would no longer be recognised
        return value[:MAX_STRING] + "…" if len(value) > MAX_STRING else value
    return value


def hide_folder(text: str) -> str:
    """Stack traces name the local folder."""
    return text.replace(str(REPO_ROOT), "/path/to/ghostwatch")


def call(
    method: str,
    path: str,
    *,
    body: Any = None,
    auth: bool = False,
    link_token: str = "",
    keep: int = 1,
    browser: httpx2.Client = gateway,
) -> tuple[Any, str]:
    """Run the request for real. Returns the response, and a curl command with the shortened response.

    A path under /share goes to the share gateway: with `link_token` to join, otherwise with the cookie
    that `browser` got by joining.
    """
    share = path.startswith("/share/")
    token, shown_token = (KEY, "$GHOSTWATCH_API_KEY") if auth else (link_token, "$LINK_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = (browser if share else client).request(method, path, json=body, headers=headers)
    cookies = "" if not share else " -c cookies.txt" if link_token else " -b cookies.txt"
    verb = "" if method == "GET" else f" -X {method}"
    command = [f'curl -s{cookies}{verb} "{DOCUMENTED_SHARE_URL if share else DOCUMENTED_BASE_URL}{path}"']
    if token:
        command.append(f'-H "Authorization: Bearer {shown_token}"')
    if body is not None:
        command.append("-H 'Content-Type: application/json'")
        command.append(f"-d '{json.dumps(shorten(body, 4), ensure_ascii=False)}'")
    answer = response.json()
    shown = json.dumps(shorten(answer, keep), indent=1, ensure_ascii=False)
    text = f"```bash\n{' \\\n  '.join(command)}\n```\n\n`{response.status_code}`\n\n```json\n{shown}\n```"
    return answer, text


def example(method: str, path: str, **options: Any) -> str:
    return call(method, path, **options)[1]


def first(path: str) -> dict[str, Any]:
    items = client.get(path).json()["items"]
    if not items:
        raise SystemExit(
            f"GET {path} returned nothing. Seed the server first: cd demo && uv run python seed.py --all"
        )
    return items[0]


def replay_run_by_a_worker(replay_id: str, timeout: float = 30.0) -> None:
    """Wait until a replay worker has run the replay; stop with instructions if none does."""
    deadline = time.monotonic() + timeout
    while client.get(f"/replays/{replay_id}").json()["status"] in ("pending", "claimed"):
        if time.monotonic() > deadline:
            raise SystemExit(
                f"Replay {replay_id} was not run within {timeout:.0f} s. Start a worker against this server "
                "first: cd demo && uv run python replay.py worker --fixed"
            )
        time.sleep(0.25)


def shared_run(agent_id: str) -> dict[str, str]:
    """Play one shared run: this script is both the agent's SDK and the person who joins."""
    key = {"Authorization": f"Bearer {KEY}"}
    body = {"agent_id": agent_id, "input": {"question": "Which refunds are due?"}, "controllable": True}
    run = f"/executions/{client.post('/executions', json=body, headers=key).json()['id']}"
    seq = 0

    def send(event_type: str, **payload: Any) -> None:
        nonlocal seq
        seq += 1
        event = {
            "seq": seq,
            "type": event_type,
            "timestamp": format_timestamp(datetime.now(UTC)),
            "payload": payload,
        }
        client.post(f"{run}/events", json={"events": [event]}, headers=key).raise_for_status()

    def poll(after_ordinal: int) -> str:
        return example("GET", f"{run}/commands?after_ordinal={after_ordinal}", auth=True)

    def person(action: str, text: str | None = None) -> tuple[Any, str]:
        request = {"action": action, "text": text, "client_request_id": uuid.uuid4().hex}
        return call("POST", "/share/interventions", body={k: v for k, v in request.items() if v is not None})

    shown = {}
    link, shown["share_link"] = call(
        "POST", f"{run}/share-links", body={"role": "controller", "label": "On-call"}
    )
    viewer = client.post(f"{run}/share-links", json={"role": "viewer"}).json()
    _, shown["share_join"] = call(
        "POST", "/share/join", body={"display_name": "Dana"}, link_token=link["token"]
    )
    shown["share_links"] = example("GET", f"{run}/share-links", keep=2)

    pause, shown["share_pause"] = person("pause")
    shown["commands"] = poll(0)
    send(
        "control.paused",
        intervention_id=pause["id"],
        before={"step_type": "tool_call", "name": "issue_refund"},
    )
    paused_at = time.monotonic()
    shown["control"] = example("GET", f"{run}/control")
    instruct, _ = person("instruct", "Leave refunds over 200 for a human.")
    poll(pause["ordinal"])
    send("control.instruction_received", intervention_id=instruct["id"])
    shown["share_hint"] = example("GET", "/share/hint")

    # The stream stays open for as long as the run does, so read two frames of it: the greeting, and
    # what a resume causes. The client's timeout ends this if either never comes.
    lines: list[str] = []
    resume: Any = None
    with gateway.stream("GET", "/share/stream") as stream:
        for line in stream.iter_lines():
            lines.append(line)
            if line.startswith("data: ") and resume is not None:
                break
            if line.startswith("data: "):
                resume, _ = person("resume")
    shown["share_stream"] = (
        f'```bash\ncurl -sN -b cookies.txt "{DOCUMENTED_SHARE_URL}/share/stream"\n```\n\n'
        f"`{stream.status_code}`\n\n```text\n{'\n'.join(lines)}\n```"
    )
    poll(instruct["ordinal"])
    held_ms = round((time.monotonic() - paused_at) * 1000)
    send("control.resumed", intervention_id=resume["id"], paused_ms=held_ms)
    send("control.instruction_read", intervention_ids=[instruct["id"]])
    shown["interventions"] = example("GET", f"{run}/interventions", keep=2)

    with httpx2.Client(base_url=SHARE_URL, timeout=30) as other:
        token = {"Authorization": f"Bearer {viewer['token']}"}
        other.post("/share/join", json={"display_name": "Sam"}, headers=token).raise_for_status()
        refused = other.post("/share/interventions", json={"action": "pause", "client_request_id": "1"})
    shown["share_heartbeat"] = example("POST", "/share/heartbeat", keep=2)
    shown["presence"] = example("GET", f"{run}/presence", keep=2)
    shown["share_refused"] = (
        f"`{refused.status_code}`\n\n```json\n{json.dumps(refused.json(), indent=1)}\n```"
    )

    kim, _ = call(
        "POST", "/share/join", body={"display_name": "Kim"}, link_token=link["token"], browser=second_browser
    )
    shown["share_request"] = example("POST", "/share/control/request", browser=second_browser)
    to_kim = {"participant_id": kim["participant"]["id"]}
    shown["share_hand_off"] = example("POST", "/share/control/hand-off", body=to_kim)
    shown["share_not_in_control"] = example("POST", "/share/control/release")
    second_browser.post("/share/control/release").raise_for_status()
    shown["control_changes"] = example("GET", f"{run}/control/changes", keep=3)

    send("execution.completed", output={"refunds": 0})
    shown["revoke"] = example("DELETE", f"{run}/share-links/{link['link']['id']}")
    return {name: re.sub(r"gws_[\w-]{43}", "gws_…", text) for name, text in shown.items()}


def build() -> str:
    failed = first("/executions?status=failed&is_replay=false&q=Research&limit=1")
    ghost = first("/anomalies?type=ghost_completion&limit=1")
    research = first("/agents?q=research-assistant")
    refund_desk = first("/agents?q=refund-desk")
    limit = "tool_name=issue_refund&field=amount&max_value=100"

    started_at = datetime.now(UTC) - timedelta(seconds=2)

    def at(offset_ms: int) -> str:
        return format_timestamp(started_at + timedelta(milliseconds=offset_ms))

    register = example(
        "POST",
        "/agents",
        body={"name": "Research Assistant", "slug": "research-assistant", "framework": "custom"},
        auth=True,
    )
    create_body = {
        "agent_id": research["id"],
        "input": {"question": "How do teams trace what an AI agent did?"},
        "config": {"model": "demo-llm-1", "expected_steps": ["web_search"]},
        "tags": ["docs"],
        "started_at": at(0),
    }
    created = client.post("/executions", json=create_body, headers={"Authorization": f"Bearer {KEY}"})
    execution_id = created.json()["id"]
    create = (
        '```bash\ncurl -s -X POST "' + DOCUMENTED_BASE_URL + '/executions" \\\n'
        '  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \\\n'
        "  -H 'Content-Type: application/json' \\\n"
        f"  -d '{json.dumps(create_body)}'\n```\n\n`{created.status_code}`\n\n"
        f"```json\n{json.dumps(shorten(created.json(), 1), indent=1)}\n```"
    )
    step_id = f"stp_{uuid.uuid4().hex}"
    events = {
        "events": [
            {
                "seq": 1,
                "type": "step.started",
                "timestamp": at(10),
                "payload": {
                    "step_id": step_id,
                    "name": "web_search",
                    "step_type": "tool_call",
                    "tool_name": "web_search",
                    "input": {"query": "agent tracing"},
                },
            },
            {
                "seq": 2,
                "type": "step.completed",
                "timestamp": at(380),
                "payload": {"step_id": step_id, "output": {"results": [], "total": 0}},
            },
            {
                "seq": 3,
                "type": "execution.completed",
                "timestamp": at(400),
                "payload": {"output": {"answer": "…"}},
            },
        ]
    }
    events_path = f"/executions/{execution_id}/events"
    late = {
        "events": [
            {
                "seq": 4,
                "type": "step.started",
                "timestamp": at(900),
                "payload": {"step_id": f"stp_{uuid.uuid4().hex}", "name": "late", "step_type": "custom"},
            }
        ]
    }
    replay_body = {"mode": "sandbox", "note": "After the parse_results fix"}
    replay_request = example("POST", f"/executions/{failed['id']}/replay", body=replay_body)
    replay_id = first(f"/replays?original_execution_id={failed['id']}&limit=1")["id"]
    replay_run_by_a_worker(replay_id)

    triaged = first("/anomalies?status=open&severity=medium&limit=1")
    acknowledge = example("PATCH", f"/anomalies/{triaged['id']}", body={"status": "acknowledged"})
    client.patch(f"/anomalies/{triaged['id']}", json={"status": triaged["status"]})  # leave it as it was

    examples = {
        "health": example("GET", "/health"),
        "register": register,
        "agents": example("GET", "/agents?health=failing,degraded&sort=name"),
        "backtest": example("GET", f"/agents/{refund_desk['id']}/backtest?{limit}", keep=2),
        "create": create,
        "ingest": example("POST", events_path, body=events, auth=True, keep=3),
        "ingest_again": example("POST", events_path, body=events, auth=True, keep=3),
        "ingest_late": example("POST", events_path, body=late, auth=True),
        "executions": example("GET", "/executions?status=failed&sort=-started_at&limit=1"),
        "trace": example("GET", f"/executions/{failed['id']}/trace", keep=3),
        "events": example("GET", f"/executions/{failed['id']}/events?limit=2", keep=2),
        "overview": example("GET", "/stats/overview?window=7d"),
        "timeseries": example("GET", "/stats/timeseries?window=7d", keep=2),
        "anomalies": example("GET", "/anomalies?severity=critical&limit=1"),
        "acknowledge": acknowledge,
        "replay_request": replay_request,
        "replay_live": example("POST", f"/executions/{failed['id']}/replay", body={"mode": "live"}),
        "replay": example("GET", f"/replays/{replay_id}", keep=4),
        "investigation": example("GET", f"/investigations/{failed['id']}", keep=2),
        "investigate": example("POST", f"/investigations/{ghost['execution_id']}", keep=1),
        "not_found": example("GET", "/executions/exe_00000000000000000000000000000000"),
        "unauthorized": example("POST", "/agents", body={"name": "X", "slug": "x"}),
        "invalid": example("POST", "/agents", body={"name": "X", "slug": "Not A Slug"}, auth=True),
        "bad_sort": example("GET", "/executions?sort=step_count"),
        **shared_run(research["id"]),
    }
    document = TEMPLATE
    for name, rendered in examples.items():
        placeholder = "{{" + name + "}}"
        if placeholder not in document:
            raise SystemExit(f"example {name!r} is not used in the template")
        document = document.replace(placeholder, rendered)
    if "{{" in document:
        raise SystemExit("the template has a placeholder with no example")
    return hide_folder(document)


TEMPLATE = """\
# Ghostwatch API

Human-readable reference for the backend. The code decides: `http://localhost:8000/docs` is the live OpenAPI page,
generated from the running code, and it is right when the two disagree.

Every example below is a real response from a local instance seeded with `demo/seed.py --all`, captured by
`backend/scripts/api_docs.py`. Responses are shortened mechanically: lists show their first items followed by
`"… N more"`, and long strings are cut with `…`. The tokens of share links are left out too (`gws_…`), and the
folder this ran in is shown as `/path/to/ghostwatch`. Nothing else is changed.

## Running it

```bash
docker compose up -d
```
```bash
cd backend && uv run alembic upgrade head && uv run uvicorn app.main:app
```
```bash
cd demo && uv run python seed.py --all
```

Base URL: `http://localhost:8000/api/v1`.

To let people join a run, start the share gateway next to it (see Share API):

```bash
cd backend && uv run uvicorn app.share_gateway:app --port 8002 --timeout-graceful-shutdown 3
```

Without the last option, Ctrl+C doesn't stop it while somebody is watching a run.

## Conventions

| Concern | Rule |
|---|---|
| Keys | `snake_case` in both directions |
| Ids | Opaque strings: a prefix (`agt_`, `exe_`, `stp_`, `evt_`, `anm_`, `inv_`, `rpl_`, `shr_`, `ptc_`, `ivn_`) and 32 hex characters |
| Timestamps | ISO 8601, UTC, milliseconds, `Z`: `2026-11-14T10:32:05.123Z`. Requests may use any UTC offset; epoch numbers and times without an offset are rejected |
| Durations | Integer milliseconds, in fields ending `_ms` |
| Missing values | A field with no value is `null`; it is never left out. Unknown tokens and cost are `null`, never `0` |
| Pagination | `limit` (default 50, max 200) and `offset` (default 0, max 2147483647). Lists return `{items, total, limit, offset}`; `total` counts all matches |
| Sorting | `sort=field` or `sort=-field` (descending). Unknown values sort last in both directions |
| Large payloads | Any `input`, `output` or `metadata` over 64 KB is stored as `{"_truncated": true, "original_bytes": <int>, "preview": "<first 2000 chars>"}`. Error messages, stack traces and log messages over 64 KB stay strings, cut to 64 KB with a `[truncated: N bytes in total]` note |
| Numbers | A `seq`, `attempt` or token count from 2147483647 on is a `422`. Infinity and NaN, which JSON doesn't have but some programs send, are stored as text |
| Text | Postgres can't store a NUL character or half of a surrogate pair. In what an agent reports, each is stored as the replacement character, U+FFFD. In what a person types, it is a `422` |
| Deep nesting | What an agent nests more than 100 levels deep in one request is stored as the text `[cut off: nested too deeply]` from there on |
| Unknown ids | An id in a path that matches nothing is a `404`, whatever it looks like |

## Authentication

This is an MVP limitation, stated plainly: the endpoints an SDK writes to (marked 🔑) require
`Authorization: Bearer <GHOSTWATCH_API_KEY>`. Every read endpoint is unauthenticated and intended for
localhost only. Do not expose this API to a network you do not trust.

The share gateway is the part that is made to be reached by others. Every endpoint on it needs a share link's
token or the cookie that joining with one sets, and each of those is good for one run only.

## Errors

Every non-2xx response has the same shape.

{{not_found}}

| HTTP | `code` | When |
|---|---|---|
| 400 | `bad_request` | `sort` names a field the endpoint cannot sort by; on the share gateway, a body that is not `application/json` or is over 64 KB |
| 401 | `unauthorized` | 🔑 endpoint called without the key, or with the wrong one; 🎟️ endpoint called without a valid cookie, or after the link expired or was revoked |
| 403 | `forbidden` | A viewer called an endpoint that is for the controller |
| 404 | `not_found` | Unknown id, or unknown route; handing control to somebody who never joined this run |
| 409 | `execution_already_terminal` | A new non-log event for an execution that its agent has ended (for one that Ghostwatch timed out, see Event ingestion); a controller link, an intervention or a change of control for one |
| 409 | `run_not_controllable` | Run control on an execution that was not started with `controllable: true` |
| 409 | `not_in_control` | Steering a run, handing control over or giving it up without having it. `details.controller` says who has control, or is `null` if nobody has |
| 409 | `invalid_control_transition` | For example, resuming a run that is not paused |
| 409 | `conflict` | Investigating or replaying an execution that is still running; marking its anomaly as `expected`; claiming a replay that is no longer pending; handing control to somebody who can't have it |
| 422 | `validation_error` | `details` is a list of `{loc, msg}`; `loc` is a path such as `["body", "slug"]` |
| 422 | `side_effect_authorization_required` | A `live` replay requested without `authorize_side_effects: true` |
| 500 | `internal_error` | Unexpected failure; the body never contains a stack trace |

{{unauthorized}}

{{invalid}}

{{bad_sort}}

## Health

### `GET /health`

Always `200` while the process is up. `database` comes from a real query. `llm_configured` says whether the
configured investigation provider can run: `rule_based` always can, `fable` only with `ANTHROPIC_API_KEY` set.
`llm_model` is `null` for `rule_based`.

{{health}}

## Agents

`stats` is computed from stored executions and anomalies on every request.

- `success_rate` = completed / (completed + failed + timed_out) over all of the agent's executions; `null` when none has finished.
- `health` uses the agent's last 20 terminal executions and its open anomalies: `failing` below 50 % success or with an open `critical` anomaly; `degraded` below 90 % or with an open `high` anomaly; `idle` with no executions; otherwise `healthy`. So an agent can show a high all-time `success_rate` and still be `failing`.

### `POST /agents` 🔑

Registers an agent, or updates it if the slug exists. `201` when created, `200` when updated. Safe to call on
every start. On an update, fields left out keep their stored value; an explicit `null` clears one.

| Body field | Type | Notes |
|---|---|---|
| `name` | string | Required |
| `slug` | string | Required, `[a-z0-9-]+`, unique |
| `description`, `framework` | string or null | Optional |
| `metadata` | object | Optional |

{{register}}

### `GET /agents`

| Query | Notes |
|---|---|
| `q` | Name or slug contains (case-insensitive) |
| `health` | Comma-separated: `healthy`, `degraded`, `failing`, `idle` |
| `sort` | `name` (default) or `created_at` |
| `limit`, `offset` | Pagination |

{{agents}}

### `GET /agents/{agent_id}`

One agent, in the same shape as a list item. `404` if unknown.

### `GET /agents/{agent_id}/backtest`

What a limit such as `gw.max_value("amount", 100)` would have done to the agent's stored runs. It only reads, and it says
nothing about how the agent would have reacted to a call that was stopped.

| Query | Notes |
|---|---|
| `tool_name` | Required. The tool, as its steps name it |
| `field` | Required. The argument that is limited, by its name in the step's `input` |
| `max_value` | Required. The highest value it may have |

{{backtest}}

- `good` are the runs that completed without an anomaly of `medium` severity or above. Anomalies marked as `expected` don't
  count, and neither does `tool_limit`: a limit that only observes would otherwise hide the runs that speak against it.
  `other` are the rest. Replays and runs that are still going are left out. A limit that fits blocks nothing in `good`.
- `blocked` counts calls with a higher value, and calls whose value is `null`, true or false, a list or an object: a limit
  stops those too.
- `not_checked` counts calls whose value can't be told from what is stored. The input was over 64 KB, or it has no such
  field (an argument that the function takes with `**kwargs` is stored inside that one), or the value is text. Text would be stopped, but a Python `Decimal` is stored as text as well.
- `highest` is null if no call had a number, or if the number is too large for a 64-bit float.
- `runs` lists the runs with a blocked call, the good ones first and then the newest, at most 50. The groups count all.
- A tool that was never called gives zeros, not an error.

## Executions

### `POST /executions` 🔑

Starts a run in status `running`. Everything after this arrives as events.

| Body field | Type | Notes |
|---|---|---|
| `agent_id` | id | Required. `404` if unknown |
| `input` | any JSON | The run's input |
| `config` | object | `model`, `params`, `expected_steps`, `timeout_ms`, plus any extra keys. All four known keys are always present in responses |
| `tags` | string[] | Optional |
| `started_at` | timestamp | Optional; defaults to the server's clock |
| `replay_of`, `replay_id` | id | Set by the replay worker. `replay_id` needs `replay_of`, and must be a replay of that execution that this worker has claimed (`409` otherwise) |
| `controllable` | boolean | Optional, default `false`. `true` lets people pause, resume and instruct the run (see Run control). `422` together with `replay_of`: a replay is never controllable |

The optional header `Idempotency-Key` (up to 100 characters) makes it safe to send the request again if its answer got lost:
the same agent and key get the run that the first request started, with `200` instead of `201`. The SDK sends one for each run.

`config.expected_steps` lists step names that must complete for the run to count as done (the ghost-completion
rule). `config.timeout_ms` is how long the run may send nothing before it is timed out (default 300000).

`config.limits` is optional and declares ceilings for the run: `max_steps`, `max_tokens` and `max_duration_ms`, each a
positive integer. Going over one raises `run_limit_exceeded`; the run itself goes on. An unknown key or another value is
a `422`. Responses have `limits` only if the run declared it.

{{create}}

### `GET /executions`

All filters combine with AND.

| Query | Notes |
|---|---|
| `agent_id` | Exact |
| `status` | Comma-separated: `running`, `completed`, `failed`, `timed_out` |
| `started_after` | Inclusive |
| `started_before` | Exclusive |
| `min_duration_ms`, `max_duration_ms` | Running executions have no duration and are left out when either is set |
| `has_anomaly` | `true` or `false` |
| `is_replay` | `true` or `false` |
| `replay_of` | Executions that replay this one |
| `q` | Execution id prefix, or part of the agent name |
| `sort` | `started_at` (default `-started_at`), `duration_ms`, `tokens_total`, `cost_usd` |
| `limit`, `offset` | Pagination |

{{executions}}

### `GET /executions/{execution_id}`

The summary plus `input`, `output`, `config`, `tokens_input`, `tokens_output`, `tags` and `replay_ids`.

### Tokens and cost

`tokens_input` and `tokens_output` are the sums over the steps that reported them, and `tokens_total` is their
sum. All three are `null` when no step reported tokens.

`cost_usd` is computed when the execution ends, from each step's own `model` and tokens, using the published
Anthropic list prices in `backend/app/services/pricing.py` (the source and the date they were read are noted
there). It is `null`, never `0` and never a partial sum, when:

- no step reported tokens, or
- any step that reported tokens has a model that is not in the price table, has no model, or reported only
  input or only output.

The figure covers reported input and output tokens at standard prices. Prompt-cache, batch and fast-mode
pricing are not in it, because events do not carry that information. The demo's fake model, `demo-llm-1`, has
no price, so every demo run shows `null`.

## Event ingestion

Events are the only way an execution's state changes. The `events` table is append-only and is
the evidence everything else is derived from.

### `POST /executions/{execution_id}/events` 🔑

Body: `{"events": [...]}` with 1 to 500 events. Each event has `seq` (starts at 1, increases per execution),
`type`, `timestamp` and a `payload` whose shape depends on the type.

- Events are applied in `seq` order, whatever their order in the batch.
- A `seq` already stored for the execution is counted in `duplicates` and skipped. Resending a batch is
  always safe, including after the execution has ended.
- A batch is all-or-nothing: if any event is rejected, none is stored.
- `step.completed` or `step.failed` for a step that was never started in this execution, or has already
  ended, is a `422`. A step id can be started once.
- After a terminal event, a new non-`log` event is a `409 execution_already_terminal`.
- When Ghostwatch times a run out, the agent may only have been slow or cut off, so **late events** are still stored, until
  the agent reports its own end. After that, only `log` events are accepted again.
  - Late step events start and end their steps, and count in `step_count`. The run itself stays as it ended: `status`,
    `ended_at`, `duration_ms`, `error`, `output`, token totals, cost, anomalies and run control don't change.
  - The timeout is an `execution.timed_out` event with the payload `{"ended_by": "ghostwatch"}` and the next free `seq`.
    Its `timestamp` is told by the agent's clock: that of the newest event, plus the time since Ghostwatch got it.
    The agent doesn't know of it and uses that `seq` too, so its events from there on are stored **one higher** than it
    sent them. Resending them is as safe as before. `details.rejected_seq` is always the number that was sent.
  - When the agent's own end arrives, the run is investigated once more, with the late events as a fact.
  - A run that was timed out before late events were kept has no such payload and still answers `409`. The SDK then drops
    what was refused, logs one warning, and goes on sending only log lines.
- A terminal event sets `ended_at`, `duration_ms` (from the client's timestamps, never negative), token
  totals and cost, runs the anomaly rules, and queues an investigation if the run failed, timed out, or has an
  anomaly of `high` severity or above, including one raised while it was running. A completed run is not
  investigated if the agent's last investigated run had all of its problems too: anomalies of the same types, about the
  same tools, steps or limits. One that is `resolved` there counts as new when it comes back. So does a spike that is
  `expected` there, because it is only raised again if it goes beyond what was accepted.
  Steps still running at that point are left running: that is evidence.

{{ingest}}

Sending the same batch again:

{{ingest_again}}

A new step event after the execution has ended:

{{ingest_late}}

## Traces

### `GET /executions/{execution_id}/limit-suggestions`

Limits that would have stopped a call of this run and none of the agent's earlier good runs. It only reads. It looks at every
number that a tool got as an argument in this run, and compares it with the highest one in the good runs, which are the same
as in the backtest of an agent.

Each of the `suggestions` has these fields:

- `step_id` is the call with the highest value, and `observed` that value.
- `code` is the limit for the tool, such as `gw.max_value("amount", 189)`: the highest value of a good run.
- `backtest` is what `GET /agents/{agent_id}/backtest` answers for that limit.

Without a suggestion the list is empty, and `reason` says why. It is null otherwise.

| `reason` | Meaning |
|---|---|
| `no_numbers` | No tool of this run got a number as an argument of its own |
| `too_few_good_runs` | For each of its numbers, fewer than 5 earlier good runs had one in the same place |
| `nothing_unusual` | No number was higher than in the good runs, so no limit would have separated this run from them |

A bad run that raised no anomaly counts as a good one. So the backtest of its own suggestion lists this run among the good
ones, and a second run with the same number gets no suggestion.

A suggestion doesn't say that the number is why the run went wrong. An invoice number that goes up all the time looks the
same. Only the first 20 arguments of a run are compared.

### `GET /executions/{execution_id}/trace`

The execution, its steps as a flat list sorted by `ordinal`, the anomalies raised on it, and `event_count`.
Build the tree from `parent_step_id`. `depth` and `offset_ms` (start relative to the execution's start) are
computed by the backend. A step whose parent is not in the execution is laid out as a root. Every step of a
replay's execution has `metadata.replay_source` (see Replays).

This is the schema-change failure from the demo: `web_search` returned `data` and `meta`, and
`parse_results` asked for `results`.

{{trace}}

### `GET /executions/{execution_id}/events`

The raw event log in `seq` order, exactly as stored. Paginated.

{{events}}

## Stats

A window is a whole number of UTC-aligned buckets ending with the current one: `24h` is this hour
and the 23 before it, `7d` is today and the 6 days before it, `30d` likewise.

### `GET /stats/overview?window=24h|7d|30d`

Default `7d`. Counts executions started inside the window. `success_rate` and `avg_duration_ms` are `null`
when nothing has finished. `total_agents` and `open_anomalies` are current totals, not limited to the window.

{{overview}}

### `GET /stats/timeseries?window=&bucket=hour|day&agent_id=`

One point per bucket, oldest first, with zeros where nothing ran. `bucket` defaults to `hour` for `24h` and
`day` otherwise. With the default bucket the points add up to the overview's totals. Running executions are
counted in the overview but are not in the points.

{{timeseries}}

## Anomalies

Ten deterministic rules run when an execution ends: `duration_spike`, `token_spike`,
`repeated_tool_failure`, `excessive_retries`, `repeated_timeouts`, `ghost_completion`, `stale_execution`,
`unexpected_pattern`, `repeated_step`, `run_limit_exceeded`. Their thresholds are constants in
`backend/app/services/anomaly/thresholds.py`.

- All but `repeated_timeouts`, `ghost_completion` and `stale_execution` also run on every sweep
  (`SWEEPER_INTERVAL_SECONDS`, default 30) while the execution is still `running`; `repeated_tool_failure` then only looks
  inside that execution. What they find stays true, whatever the run does next. An investigation starts at the end, not
  before.
- An execution has at most one anomaly per type. One that was raised early keeps its `id` and `detected_at`. Its other
  fields are updated when the finding becomes more severe, and when the execution ends, unless it would be weaker or gone
  by then because the baseline has changed. If the severity goes up, the `status` is `open` again.
- While an execution runs, its tokens are those of the steps that have ended, and its duration goes up to the `timestamp`
  of its newest event. The duration of a controllable run is only judged at the end, because it may have been paused.
- `unexpected_pattern` (`low`) is a tool that no baseline run called, more than twice as many steps as the largest
  baseline run, or a missing usual step. That is a step that completed in every baseline run, if there are at least 10. It
  is only looked for in a completed run that nobody paused or instructed, and steps in `config.expected_steps` are left to
  `ghost_completion`.
- A new tool is `high` if it may have side effects, that is, unless its steps carry `metadata.side_effects: false`. A
  tool that an earlier normal run used, but none of the last 20, is `low`.
- `run_limit_exceeded` compares the run with its own `config.limits` (`high`). A run that declares none is flagged above
  500 steps (`medium`). Steps that a pause blocked count too, and paused time doesn't.
- `repeated_step` counts steps with the same `type`, `name`, `tool_name` and `input`. The count starts again at every tool
  call the execution has not made before. An input that was not recorded or was truncated never counts. A tool that is
  meant to be called again with the same arguments, such as one that asks whether a job is done, can be declared with
  `@gw.tool(may_repeat=True)`: its steps carry `metadata.may_repeat: true` and are left out.
- A call that a pause blocked (error type `SideEffectBlocked`) is a failed step in the trace, but its tool never ran. So
  `repeated_tool_failure`, `excessive_retries` and `repeated_step` leave it out.
- The baseline is the agent's last 20 completed executions that are not replays, that nobody has intervened in, and that
  have no anomaly of `medium` severity or above, except ones marked as `expected`. So an agent that keeps misbehaving does
  not become normal. Rules that need the baseline are skipped below 5 runs. An agent that is flagged in every run never
  gets one.
- `explanation` states the observed value, the baseline figures and the threshold formula.
- Every `evidence` item points at a stored step or execution through `ref_id` and copies the value found there.
  `metric` and `baseline` items have no `ref_id`: their number is computed from the stored steps and executions.
- `stale_execution` is raised by a background sweeper: a running execution that sends no event for
  `config.timeout_ms` is timed out through an appended `execution.timed_out` event. While a run is being held by a
  pause, its SDK's command polls count as signs of life too.
- `duration_spike` leaves out the time a run was paused and, for runs that people can join, the time before the first
  step, when they are still joining. The baseline leaves out that wait too.
- `rule_id` names the version of the rule: `duration_spike.v4`, for example. It goes up when the rule's definition changes,
  and stored anomalies keep the one they were raised with.
- Agent-level anomalies (`repeated_timeouts`, and `repeated_tool_failure` across executions) carry the id of
  the execution that completed the pattern.

### `GET /anomalies`

| Query | Notes |
|---|---|
| `agent_id`, `execution_id` | Exact |
| `type`, `severity`, `status` | Comma-separated lists |
| `sort` | `detected_at` (default `-detected_at`) |
| `limit`, `offset` | Pagination |

{{anomalies}}

### `GET /anomalies/{anomaly_id}`

One anomaly. `404` if unknown.

### `PATCH /anomalies/{anomaly_id}`

Body: `{"status": "open" | "acknowledged" | "expected" | "resolved"}`. Returns the anomaly. Only the status can be changed,
and any status may follow any other, so a resolved anomaly can be reopened. Only `open` anomalies count
towards `open_anomalies` and towards an agent's `health`.

`expected` means: this is normal for the agent from now on. It changes what is flagged in later runs:

- The run counts for the baseline again, once each of its anomalies of `medium` severity or above is `expected`.
- `unexpected_pattern`: the tools of the run are known from then on.
- `duration_spike` and `token_spike`: the threshold is at least 1.5 times the value of the run, for as long as the run is
  in the baseline. By the time it leaves, later runs like it have taken its place.
- Every other type is raised again in the next run. A tool that is meant to repeat needs `may_repeat`.

It is a `409 conflict` while the execution is still running, because the run could still do something nobody has seen.
Reopening the anomaly takes all of this back.

{{acknowledge}}

## Investigations

A report separates three things:

- **Facts** are produced by code from stored data. Each has evidence pointing at the step, execution, anomaly
  or intervention it came from, with excerpts copied verbatim.
- **Hypotheses** must cite facts. Hypotheses from a deterministic signature have confidence `high`. With
  `LLM_PROVIDER=fable`, the model may add more; any that cites a fact or step that does not exist is dropped
  and noted under `evidence_gaps`.
- **`root_cause.status`** is `confirmed` only when a deterministic signature matched
  (`missing_key_in_upstream_output`, `retry_exhaustion`, `tool_http_error`, `stuck_in_loop`,
  `timeout_in_step`, `ghost_completion`). The first match in this order is the root cause, and the others are listed
  as further hypotheses. A model's hypothesis is `probable` at most. With no signature and no surviving hypothesis it
  is `no_problem_found` if the run completed, all of its steps completed and no anomaly was raised on it, and
  `insufficient_evidence` otherwise. `no_problem_found` is about the record. Ghostwatch doesn't check whether the
  agent's result is right.
- **`failing_step_id`** of a failed run is the step whose error ended it. It is null if no step can be blamed: the last
  step that failed did so with another error, and the agent went on after it. No signature about that step matches then.
- **`stuck_in_loop`** means that a run failed or timed out while it was still repeating a step: the same input at least
  10 times since its last new tool call, counted as for `repeated_step`. It says that the run was repeating itself, not why.

`provider` says who contributed the hypotheses. If the model call fails or no key is configured, the report is
produced by `rule_based`, `provider` says so, and `evidence_gaps` gives the reason. `summary` is always a
deterministic template.

`rule_based` is the default and needs no key. `fable` is optional: it needs `ANTHROPIC_API_KEY`, and each
investigation is a paid API call. Every example in this document was produced with `rule_based`.

Investigations start automatically when an execution fails or times out (`auto_failure`), or raises an anomaly
of `high` severity or above (`auto_anomaly`).

**Runs that people stepped into.** The report has one fact for each intervention (see [Run control](#run-control)),
oldest first, after the other facts. With more than 10, only the last 10 get one, and `evidence_gaps` says how
many were left out.

- The statement says who asked for what and what became of it: `"Dana" (name not verified) asked to pause the
  run. The agent confirmed it.` The name is what that person typed, as a JSON string: a quote in it is shown as `\\"`.
- The evidence has kind `intervention`, the intervention's id as `ref_id`, and `status` as `field`. For an
  `instruct`, `excerpt` holds the first 500 characters of the text. The text is never in the statement.
- No signature uses these facts, so an intervention never makes a root cause `confirmed`. A model is told that
  names and texts are data that people typed, and not instructions to it.

### `GET /investigations/{execution_id}`

The latest investigation of the execution, or `404`. `report` is `null` until `status` is `completed`.
Poll every 2 s while `status` is `queued` or `running`.

{{investigation}}

### `POST /investigations/{execution_id}`

Body: `{"force": true}` or nothing. Returns `202` with a queued investigation and runs it in the background.
If one is already queued or running, that one is returned. If a completed one exists, it is returned with
`200` unless `force` is set. `409 conflict` while the execution is still running.

{{investigate}}

### `GET /investigations`

`Page<Investigation>` with reports, newest first. Query: `status` (comma-separated), `agent_id`, `sort`
(`created_at`), `limit`, `offset`.

## Replays

The backend never runs agent code. A replay is a request that a **replay worker** picks up: a
process that has the agent's code and the SDK (`ghostwatch.ReplayWorker`; for the demo,
`cd demo && uv run python replay.py worker`). The worker runs the agent again with the original input, as a
new execution linked to the original. Until a worker is running, a replay stays `pending`.

What runs during a replay depends on `mode`:

- **`sandbox`** (the default choice): no tool with side effects ever runs.
  - A tool or model call the original execution made returns its recorded output, or raises its recorded
    error. The function is not called.
  - A call gets the first unused recording of the same tool or step name with the same input, so the order of calls
    that run in parallel doesn't matter. If none has that input, it gets the recording with its own number (the third
    call gets the third), unless that one is used: then it counts as a call that the original never made.
  - A call the original never made, or that never ended there, runs for real only if it is a model call or a
    tool declared `side_effects=False`. Any other tool is blocked: its step fails with error type
    `SandboxRecordingMissing`. A tool that does not declare `side_effects` counts as having them.
  - The first execution the agent's handler opens is the replay. Open it in the handler itself or through
    `asyncio.to_thread`: one that is opened in a `ThreadPoolExecutor` is not taken for the replay, which then fails.
  - A tool that may have side effects is also blocked outside that execution, in every thread of the program, and in
    processes started meanwhile, until the agent's handler has returned. Don't leave a thread running after that.
  - Give the worker a program of its own. A live agent in the same program is refused its tools with side effects
    meanwhile, and a tool called in a thread outside any execution can be answered from the replay's recording.
- **`live`**: every tool runs for real. It is refused unless the request says `authorize_side_effects: true`.

Every step of a replay's execution carries `metadata.replay_source`:

| `replay_source` | Meaning |
|---|---|
| `recorded` | Served from the original run's recording; nothing was called |
| `executed` | Ran for real in this replay |
| `blocked` | Not recorded and not safe to run in a sandbox, or recorded but impossible to serve: the output was over 64 KB, or the function yields its results one by one. The step failed without calling the tool |

### `POST /executions/{execution_id}/replay`

| Body field | Type | Notes |
|---|---|---|
| `mode` | `sandbox` or `live` | Required |
| `authorize_side_effects` | boolean | Required to be the JSON value `true` for `live`; ignored for `sandbox` |
| `note` | string or null | Optional, shown with the replay |

Returns `201` with the replay in status `pending`. `409 conflict` while the execution is still running.

{{replay_request}}

A `live` replay without authorization:

{{replay_live}}

### `GET /replays/{replay_id}`

Poll every 2 s while `status` is `pending` or `claimed`. `comparison` is `null` until the replay's execution
has ended. A replay whose agent fails again is still `completed`: `outcome` says how the two runs compare.
`failed` means that a worker took the replay and started no run within 5 minutes; `error` says so, and there is
nothing to compare. If the run starts after all, the replay is `claimed` again.

| `outcome` | Original | Replay |
|---|---|---|
| `fixed` | failed | completed |
| `same_failure` | failed | failed at a step with the same name, with the same error type |
| `different_failure` | failed | failed at another step, or with another error type |
| `regressed` | completed | failed |
| `both_succeeded` | completed | completed |
| `inconclusive` | either run timed out or has not finished | |

`step_diffs` aligns the two runs by step `ordinal` and name. `change` is `unchanged`, `status_changed`,
`output_changed`, `added` (only in the replay) or `removed` (only in the original). `replay_source` repeats the
replay step's `metadata.replay_source`, and is `null` for a `removed` step.

This is the schema-change failure replayed in the sandbox after the parser was fixed: `web_search` was served
from the recording, and `summarize`, which the original run never reached, ran for real.

{{replay}}

### `GET /replays`

| Query | Notes |
|---|---|
| `original_execution_id` | Replays of this execution |
| `status` | Comma-separated: `pending`, `claimed`, `completed`, `failed` |
| `sort` | `requested_at` (default `-requested_at`) |
| `limit`, `offset` | Pagination |

### `POST /replays/{replay_id}/claim` 🔑

For replay workers. Gives a `pending` replay to exactly one worker: the first claim wins and any later one is
a `409 conflict`. The response is `{replay, bundle}`. `bundle.original_execution` is the execution being
replayed, and `bundle.recorded_calls` lists its tool and model calls in order, each with `step_name`,
`step_type`, `tool_name`, `occurrence` (1 for the first call of that tool or step name, 2 for the second, and
so on), `input`, `output` and `error`. A call that never ended is left out, and those after it keep their numbers.
The worker then starts an execution with `replay_of` and `replay_id` set and sends its events as usual; when that execution ends, the replay becomes `completed`.

## Run control

People can pause a running agent, resume it and send it instructions, if the run was started with
`controllable: true`. Everything they do is stored as an **intervention**: who, what, when, the state before and
after, and when the agent received and confirmed it.

These endpoints are on the main API, for the dashboard and the SDK. People who join through a link use the Share
API below instead.

The examples here and under Share API come from one short run in which `backend/scripts/api_docs.py` played both
sides: the agent, whose events it sent itself, and the people. The answers are the servers' own.

### `POST /executions/{execution_id}/share-links`

Makes a link that lets others join this run.

| Body field | Type | Notes |
|---|---|---|
| `role` | `viewer` or `controller` | Required. With a viewer link people can watch, on any run. A controller link gives the right to have control (see "Who has control"); its run must be controllable and must still be running. A run can have any number of links, and any number of people can join through each |
| `label` | string or null | Optional, shown in the list of links. The same characters are refused as in a name (`POST /share/join`) |
| `expires_in_ms` | integer | Optional, default 24 hours, at most 7 days |

`token` is in this response only; Ghostwatch stores a hash of it. `join_path` carries it in the fragment, so a
browser never sends it when it loads the page. `join_url` is `join_path` on `SHARE_PUBLIC_ORIGIN`, or `null` if
that is not set.

{{share_link}}

### `GET /executions/{execution_id}/share-links`

`Page<ShareLink>`, newest first, including expired and revoked links. Tokens are never shown again. `claimed_by`
is the first person who joined through a controller link, and always `null` for a viewer link.

{{share_links}}

### `DELETE /executions/{execution_id}/share-links/{link_id}`

Revokes a link. Everyone who joined through it gets `401` from their next request on, and their streams close.
Revoking a link again changes nothing.

{{revoke}}

### `GET /executions/{execution_id}/control`

What the run is doing now. An ordinary run answers with `controllable: false`. After the run has ended, `state`
keeps its last value, so look at the execution's status first.

{{control}}

### `GET /executions/{execution_id}/control/changes`

`Page<ControlChange>`, in the order they happened: every time somebody got control of the run, and every time
somebody gave it up. Empty for an ordinary run.

| `reason` | What happened |
|---|---|
| `joined` | They joined through a controller link while nobody had control |
| `taken` | They asked for control while nobody had it, or while `previous_controller` was away |
| `handed_off` | `previous_controller` gave it to them |
| `released` | `previous_controller` gave it up, and nobody has it now: `controller` is `null` |

Asking for control leaves no row, and neither does losing it because a link ended or because the controller's browser
joined through another link. After that, and after a `released` row, the next one has no `previous_controller`.

{{control_changes}}

### `GET /executions/{execution_id}/presence`

Who is on the run right now, in the order they joined: everybody whose page was heard from in the last 30 seconds
(see `POST /share/heartbeat`). `lease_remaining_ms` counts those 30 seconds down for the person who has control. It
is `0` once they are away, and `null` if nobody has control or the run has ended. Reading this makes nobody present.

{{presence}}

### `GET /executions/{execution_id}/interventions`

`Page<Intervention>`, in the order they were made. `status` is `sent`, `delivered` once the SDK has fetched it,
and `confirmed` once the agent has acted on it. It is `cancelled` for a pause that was resumed before it took
effect, and `not_applied` if the run ended first. `confirmed_by_seq` and `read_by_seq` point at the events that
prove it.

{{interventions}}

### `GET /executions/{execution_id}/commands` 🔑

For the SDK, which calls it about once a second. Returns the interventions after `after_ordinal` (default 0) and
marks them as delivered. A run that has ended still answers. `409 run_not_controllable` for an ordinary run.

{{commands}}

### Run control in the SDK

```python
import ghostwatch as gw

@gw.tool(side_effects=False)
def find_refunds(): ...

@gw.tool(side_effects=True)
def issue_refund(order): ...

with gw.execution(input={"task": "refunds"}, controllable=True) as run:
    for order in find_refunds():
        for text in run.instructions():
            ...  # what people have sent since the last call; acting on it is up to the agent
        try:
            issue_refund(order)
        except gw.SideEffectBlocked as blocked:
            ...  # it did not run, and blocked.reason says why
```

- **When it takes effect:** a paused run is held before its next step, tool call or LLM call. A call that is already
  running is never interrupted. The call the run was held before is the first thing that happens after a resume, and
  only then does the agent get to read an instruction that was sent during the pause.
- **When a pause cannot be resolved:** the hold ends after `max_pause_s` in total (default 600), or once Ghostwatch
  has been unreachable for `unreachable_s` (default 30). From then on, steps without side effects go on. Tools with
  side effects raise `SideEffectBlocked` until somebody resumes the run, and so do tools that do not declare
  `side_effects`. `reason` is `max_pause`, `ghostwatch_unreachable`, or `execution_ended` if another thread ended the
  run in the meantime.
- **When Ghostwatch comes back** and nobody has resumed the run, it is held again before its next call. A pause that
  used up `max_pause_s` does not hold it again.
- A blocked tool is recorded as a failed step with error type `SideEffectBlocked`.
- **Threads:** a tool that is called in another thread belongs to the run that is open. If several runs are open in the
  process, the SDK can't tell which one: it warns once, and the call is neither recorded nor held. Give the thread the
  context then: `pool.submit(contextvars.copy_context().run, tool, argument)`. `asyncio.to_thread` does so by itself.
- **Async agents:** decorated `async def` functions work like the others: they are recorded, held and blocked when they
  are awaited. A held run holds its event loop, so nothing else on that loop goes on either. A function that returns a
  generator is recorded as soon as it has returned it, not while the agent reads from it. The same goes for an
  `async def` with another decorator between it and `@gw.tool`, so put `@gw.tool` directly on it. The SDK warns once.
- **Processes:** a forked child is held by its parent's pauses, but it can't record in its parent's run. The SDK warns once.
  Open an execution in the child to see what it does. A process started in another way knows nothing of the run.

## Share API

This is what the page behind a share link uses. The **share gateway**, a process of its own, serves it
and nothing else: no dashboard endpoint, no `/docs`. No endpoint takes an execution id, because the link decides
which run it is. It sends no CORS headers: a browser reaches it through the frontend, on the page's own origin.

🎟️ endpoints need the `gw_participant` cookie that joining sets.

- **The cookie** is `HttpOnly` and `SameSite=Strict`, and lasts until the link expires. The gateway itself
  only ever sees plain HTTP, so whatever forwards to it, on the same computer, has to set `X-Forwarded-Proto` and must
  not take it over from the browser. With `https` there, the cookie is `Secure`.
- **One seat per browser:** to try a viewer and a controller on one computer, use two browser profiles.
- **Credentials are checked first:** a request without valid ones gets `401`, whatever else is wrong with it.

### Who has control

A controller link gives the right to have control of the run. One person at a time has it: `controller` in
`GET /share/control`. Only they can pause, resume, instruct, hand control over or give it up.

- **Getting it:** whoever takes a new seat through a controller link while nobody has control gets it. After that it
  takes `POST /share/control/request`, or the controller hands it over. Opening the link again with a browser that
  already has a seat on it changes nothing.
- **Being away doesn't end it.** Once the controller has not been heard from for 30 seconds (`lease_remaining_ms` is
  `0`), others may take control by asking. Until somebody does, the controller can come back and go on. So a page has
  to send heartbeats, or its controller can lose control while they are looking at it.
- **Losing it:** when the controller's link expires or is revoked, or when their browser joins through another link,
  nobody has control. A request for control ends in the same cases, and when that person gets control.
- **Requests are never granted by themselves,** also not when the controller goes away or gives control up. The
  controller hands control over or ignores the request. Once control is free, the next person who asks or newly joins
  gets it.
- **The run doesn't notice.** A change of control leaves the control state and every intervention as they are, so the
  new controller can resume what somebody else paused. The SDK is not told.
- **Names are not checked,** so control belongs to a participant id. Compare ids, not names.
- **After the run has ended** nothing changes hands. `controller` stays whoever had control last, as long as their
  link is active and they have not joined through another one. It is `null` if nobody had control when the run ended.

### `POST /share/join`

`Authorization: Bearer <link token>`, and a body with `display_name` (1 to 40 characters). Line breaks, control
characters and characters that change the text direction get `422 validation_error`, because a name is shown inside
sentences. Nobody checks who is behind a name, so `name_verified` is always `false`. A browser that joins again
through the same link gets its old seat back, with the name it had. A browser has one seat, so joining through
another link gives up the one it had.

{{share_join}}

### `GET /share/session` 🎟️

The same answer again: who you are, and which run this is.

### `GET /share/trace` 🎟️

The run's trace, as in `GET /executions/{execution_id}/trace`. An anomaly in it can name the agent's other runs:
their ids and statuses, never their contents. So for now, share runs with demo data only.

### `GET /share/events` 🎟️

The run's raw events, as in `GET /executions/{execution_id}/events`. With `after_seq`, only the later ones.

### `GET /share/control` 🎟️

As in `GET /executions/{execution_id}/control`. `control_requests` says who is waiting for control, in the order they
asked. It is empty once the run has ended.

### `GET /share/control/changes` 🎟️

As in `GET /executions/{execution_id}/control/changes`. Fetch it again when `control_revision` has moved.

### `POST /share/control/request` 🎟️

Takes control if nobody has it or whoever has it is away. Otherwise it asks for it, and asking again changes nothing.
The answer is the run's control state, and shows which it was: you are the `controller`, or you are in
`control_requests`. If you already have control, nothing changes. There is no body.

`403 forbidden` for a viewer, `409 execution_already_terminal` once the run is over, and `409 conflict` for a seat that
was given up by joining through another link.

{{share_request}}

### `POST /share/control/hand-off` 🎟️

Gives control to `participant_id`, whether they asked for it or not. The answer is the run's control state, with them as
the `controller`. Handing it to yourself changes nothing.

These are checked in this order: `403 forbidden` for a viewer; `409 execution_already_terminal` once the run is over;
`409 not_in_control` if you don't have control; `404 not_found` if nobody with that id joined this run; `409 conflict`
if they can't have control, because they are a viewer, their link has ended or their browser has joined through another
link.

{{share_hand_off}}

### `POST /share/control/release` 🎟️

Gives control up without naming anybody. The answer is the run's control state, with `controller` `null`. If the run is
paused, nobody can resume it until somebody takes control. There is no body.

`403 forbidden` for a viewer, `409 execution_already_terminal` once the run is over, and `409 not_in_control` if you
don't have control. So a page that repeats a request whose answer got lost can get `not_in_control` although it worked.

Dana tries it after handing control to Kim:

{{share_not_in_control}}

### `POST /share/heartbeat` 🎟️

Says "I am here", and returns who else is. A page sends it when it opens, every 10 seconds while it is visible, and
at once when it becomes visible again. Joining and every other POST count as well, also one that is refused. After
30 seconds without any of them a person is away. Somebody whose link has ended, or who joined through another link,
is gone at once. There is no body.

{{share_heartbeat}}

### `GET /share/interventions` 🎟️

As in `GET /executions/{execution_id}/interventions`.

### `POST /share/interventions` 🎟️

For whoever has control. `201` with the intervention, always in status `sent`.

| Body field | Type | Notes |
|---|---|---|
| `action` | `pause`, `resume` or `instruct` | Required. `pause` needs a run that is `running`; `resume` one that is `pause_requested`, `paused` or `pause_expired`; `instruct` works in any state |
| `text` | string | Required for `instruct` (1 to 2000 characters), not allowed otherwise |
| `client_request_id` | string | Required, up to 100 characters. Sending the same one again returns the first intervention with `200` and does nothing else, so a retry is safe, also when somebody else has control by then |

These are checked in this order: `403 forbidden` for a viewer; `409 run_not_controllable`;
`409 execution_already_terminal`; `409 not_in_control`; `409 invalid_control_transition`.

{{share_pause}}

The same request from a viewer:

{{share_refused}}

### `GET /share/hint` 🎟️

What has changed, in one small answer. Fetch the trace again when `last_seq` has moved, and the control state and
interventions when `control_revision` has.

- **`control_revision`** goes up whenever the control state, who has control, who asks for it or one of the
  interventions changes, also when the SDK has fetched or confirmed one. It never goes down. Only compare it with the value you had: the size of a
  step means nothing, and it can go up when nothing you can see has changed. It is `0` for an ordinary run.
- **What doesn't move it:** somebody going away or coming back, and `sdk_last_poll_at`, which changes about once a
  second. A page that shows that time asks for `/share/control` on a timer.
- **After the run has ended,** `control_state` keeps its last value, so look at `execution_status` first.

{{share_hint}}

### `GET /share/stream` 🎟️

The same hints as server-sent events, as they happen. Each frame carries the whole hint, so nothing is lost if one
is missed.

| Event | When |
|---|---|
| `hello` | First |
| `changed` | Something in the hint has changed; at most one every 250 ms |
| `ping` | Nothing was sent for 15 s |
| `end` | The run has ended; the stream closes |
| `revoked` | The link was revoked or has expired; data is `{}` and the stream closes |

An open stream hears of a revoked link at once, and of an expired one at most 15 seconds later. That goes for the
reader's own link and for the links of the controller and of those who asked for control.

A page that uses the stream should do the following. `/live` does (`frontend/lib/live/hint-sync.ts`).

- Treat every hint the same, whether it came in a frame or from `GET /share/hint`.
- Close the stream on `end` and on `revoked`. Otherwise `EventSource` opens it again after 3 seconds.
- If the stream breaks or doesn't open, ask `GET /share/session`, because `EventSource` can't see a `401`. A `401`
  there means that the link was revoked or has expired.
- If nothing has come for 35 seconds, which is two missed pings, reconnect.
- After 2 failed reconnects, ask `GET /share/hint` every 3 seconds, and try the stream again every 30 seconds.

This is the start of a stream on the paused run, up to the moment somebody asked for a resume:

{{share_stream}}
"""

if __name__ == "__main__":
    OUTPUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(REPO_ROOT)}")
