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

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_00000000000000000000000000000000"
```

`404`

```json
{
 "error": {
  "code": "not_found",
  "message": "Execution exe_00000000000000000000000000000000 does not exist.",
  "details": null
 }
}
```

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

```bash
curl -s -X POST "http://localhost:8000/api/v1/agents" \
  -H 'Content-Type: application/json' \
  -d '{"name": "X", "slug": "x"}'
```

`401`

```json
{
 "error": {
  "code": "unauthorized",
  "message": "Missing or invalid API key.",
  "details": null
 }
}
```

```bash
curl -s -X POST "http://localhost:8000/api/v1/agents" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"name": "X", "slug": "Not A Slug"}'
```

`422`

```json
{
 "error": {
  "code": "validation_error",
  "message": "Request validation failed.",
  "details": [
   {
    "loc": [
     "body",
     "slug"
    ],
    "msg": "String should match pattern '^[a-z0-9-]+$'"
   }
  ]
 }
}
```

```bash
curl -s "http://localhost:8000/api/v1/executions?sort=step_count"
```

`400`

```json
{
 "error": {
  "code": "bad_request",
  "message": "Cannot sort by 'step_count'. Allowed: cost_usd, duration_ms, started_at, tokens_total (prefix with - for descending).",
  "details": null
 }
}
```

## Health

### `GET /health`

Always `200` while the process is up. `database` comes from a real query. `llm_configured` says whether the
configured investigation provider can run: `rule_based` always can, `fable` only with `ANTHROPIC_API_KEY` set.
`llm_model` is `null` for `rule_based`.

```bash
curl -s "http://localhost:8000/api/v1/health"
```

`200`

```json
{
 "status": "ok",
 "version": "0.1.0",
 "database": "ok",
 "llm_provider": "rule_based",
 "llm_configured": true,
 "llm_model": null
}
```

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

```bash
curl -s -X POST "http://localhost:8000/api/v1/agents" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"name": "Research Assistant", "slug": "research-assistant", "framework": "custom"}'
```

`200`

```json
{
 "id": "agt_973d04ea61ed446f982c9b20150202b1",
 "name": "Research Assistant",
 "slug": "research-assistant",
 "description": "Answers a question from web search results.",
 "framework": "custom",
 "metadata": {},
 "created_at": "2026-12-28T12:26:38.869Z",
 "stats": {
  "total_executions": 26,
  "completed": 25,
  "failed": 1,
  "timed_out": 0,
  "running": 0,
  "success_rate": 0.9615384615384616,
  "avg_duration_ms": 810,
  "open_anomalies": 0,
  "last_execution": {
   "id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
   "agent_id": "agt_973d04ea61ed446f982c9b20150202b1",
   "agent_name": "Research Assistant",
   "status": "failed",
   "started_at": "2026-12-28T11:56:38.862Z",
   "ended_at": "2026-12-28T11:56:39.248Z",
   "duration_ms": 386,
   "step_count": 3,
   "tokens_total": null,
   "cost_usd": null,
   "anomaly_count": 0,
   "has_investigation": true,
   "replay_of": null,
   "error": {
    "type": "KeyError",
    "message": "'results'",
    "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_results\n    return [{\"titl…"
   }
  },
  "health": "healthy"
 }
}
```

### `GET /agents`

| Query | Notes |
|---|---|
| `q` | Name or slug contains (case-insensitive) |
| `health` | Comma-separated: `healthy`, `degraded`, `failing`, `idle` |
| `sort` | `name` (default) or `created_at` |
| `limit`, `offset` | Pagination |

```bash
curl -s "http://localhost:8000/api/v1/agents?health=failing,degraded&sort=name"
```

`200`

```json
{
 "items": [
  {
   "id": "agt_e2affb1dcd5b4e51a2d9c74d71dd086c",
   "name": "Invoice Processor",
   "slug": "invoice-processor",
   "description": "Extracts invoice fields, validates them and submits the invoice for payment.",
   "framework": "custom",
   "metadata": {},
   "created_at": "2026-12-28T12:26:39.926Z",
   "stats": {
    "total_executions": 26,
    "completed": 26,
    "failed": 0,
    "timed_out": 0,
    "running": 0,
    "success_rate": 1.0,
    "avg_duration_ms": 507,
    "open_anomalies": 1,
    "last_execution": {
     "id": "exe_d3bbfb7f58bd4af5ad1626c1a25863f8",
     "agent_id": "agt_e2affb1dcd5b4e51a2d9c74d71dd086c",
     "agent_name": "Invoice Processor",
     "status": "completed",
     "started_at": "2026-12-28T12:06:38.862Z",
     "ended_at": "2026-12-28T12:06:39.084Z",
     "duration_ms": 222,
     "step_count": 2,
     "tokens_total": null,
     "cost_usd": null,
     "anomaly_count": 1,
     "has_investigation": true,
     "replay_of": null,
     "error": null
    },
    "health": "failing"
   }
  },
  "… 1 more"
 ],
 "total": 2,
 "limit": 50,
 "offset": 0
}
```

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

```bash
curl -s "http://localhost:8000/api/v1/agents/agt_c035417658094d1782ee0ff80d55cdfb/backtest?tool_name=issue_refund&field=amount&max_value=100"
```

`200`

```json
{
 "tool_name": "issue_refund",
 "field": "amount",
 "max_value": 100.0,
 "good": {
  "runs": 27,
  "calls": 87,
  "blocked": 24,
  "not_checked": 0,
  "runs_blocked": 12,
  "highest": 189.0
 },
 "other": {
  "runs": 3,
  "calls": 8,
  "blocked": 3,
  "not_checked": 0,
  "runs_blocked": 3,
  "highest": 189.0
 },
 "runs": [
  {
   "execution_id": "exe_fdc0b6e83e6703e211791747c19b7f4e",
   "started_at": "2026-12-29T21:38:19.977Z",
   "good": true,
   "blocked": 2,
   "highest": 189.0
  },
  {
   "execution_id": "exe_a22bf96164f176041d786ff9eaa44db5",
   "started_at": "2026-12-29T21:38:19.976Z",
   "good": true,
   "blocked": 2,
   "highest": 189.0
  },
  "… 13 more"
 ]
}
```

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

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"agent_id": "agt_973d04ea61ed446f982c9b20150202b1", "input": {"question": "How do teams trace what an AI agent did?"}, "config": {"model": "demo-llm-1", "expected_steps": ["web_search"]}, "tags": ["docs"], "started_at": "2026-12-28T12:26:42.578Z"}'
```

`201`

```json
{
 "id": "exe_264ebc6bae3f481c8cb9d7e5c73a29eb",
 "agent_id": "agt_973d04ea61ed446f982c9b20150202b1",
 "agent_name": "Research Assistant",
 "status": "running",
 "started_at": "2026-12-28T12:26:42.578Z",
 "ended_at": null,
 "duration_ms": null,
 "step_count": 0,
 "tokens_total": null,
 "cost_usd": null,
 "anomaly_count": 0,
 "has_investigation": false,
 "replay_of": null,
 "error": null,
 "input": {
  "question": "How do teams trace what an AI agent did?"
 },
 "output": null,
 "config": {
  "model": "demo-llm-1",
  "params": {},
  "expected_steps": [
   "web_search"
  ],
  "timeout_ms": null
 },
 "tokens_input": null,
 "tokens_output": null,
 "tags": [
  "docs"
 ],
 "replay_ids": []
}
```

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

```bash
curl -s "http://localhost:8000/api/v1/executions?status=failed&sort=-started_at&limit=1"
```

`200`

```json
{
 "items": [
  {
   "id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
   "agent_id": "agt_973d04ea61ed446f982c9b20150202b1",
   "agent_name": "Research Assistant",
   "status": "failed",
   "started_at": "2026-12-28T11:56:38.862Z",
   "ended_at": "2026-12-28T11:56:39.248Z",
   "duration_ms": 386,
   "step_count": 3,
   "tokens_total": null,
   "cost_usd": null,
   "anomaly_count": 0,
   "has_investigation": true,
   "replay_of": null,
   "error": {
    "type": "KeyError",
    "message": "'results'",
    "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_results\n    return [{\"titl…"
   }
  }
 ],
 "total": 1,
 "limit": 1,
 "offset": 0
}
```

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

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_264ebc6bae3f481c8cb9d7e5c73a29eb/events" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"events": [{"seq": 1, "type": "step.started", "timestamp": "2026-12-28T12:26:42.588Z", "payload": {"step_id": "stp_a9a15b2275574ce388e5436ff3748b97", "name": "web_search", "step_type": "tool_call", "tool_name": "web_search", "input": {"query": "agent tracing"}}}, {"seq": 2, "type": "step.completed", "timestamp": "2026-12-28T12:26:42.958Z", "payload": {"step_id": "stp_a9a15b2275574ce388e5436ff3748b97", "output": {"results": [], "total": 0}}}, {"seq": 3, "type": "execution.completed", "timestamp": "2026-12-28T12:26:42.978Z", "payload": {"output": {"answer": "…"}}}]}'
```

`202`

```json
{
 "accepted": 3,
 "duplicates": 0,
 "execution_status": "completed"
}
```

Sending the same batch again:

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_264ebc6bae3f481c8cb9d7e5c73a29eb/events" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"events": [{"seq": 1, "type": "step.started", "timestamp": "2026-12-28T12:26:42.588Z", "payload": {"step_id": "stp_a9a15b2275574ce388e5436ff3748b97", "name": "web_search", "step_type": "tool_call", "tool_name": "web_search", "input": {"query": "agent tracing"}}}, {"seq": 2, "type": "step.completed", "timestamp": "2026-12-28T12:26:42.958Z", "payload": {"step_id": "stp_a9a15b2275574ce388e5436ff3748b97", "output": {"results": [], "total": 0}}}, {"seq": 3, "type": "execution.completed", "timestamp": "2026-12-28T12:26:42.978Z", "payload": {"output": {"answer": "…"}}}]}'
```

`202`

```json
{
 "accepted": 0,
 "duplicates": 3,
 "execution_status": "completed"
}
```

A new step event after the execution has ended:

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_264ebc6bae3f481c8cb9d7e5c73a29eb/events" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"events": [{"seq": 4, "type": "step.started", "timestamp": "2026-12-28T12:26:43.478Z", "payload": {"step_id": "stp_9c74eb838fb64304a68d6db99c341028", "name": "late", "step_type": "custom"}}]}'
```

`409`

```json
{
 "error": {
  "code": "execution_already_terminal",
  "message": "Execution exe_264ebc6bae3f481c8cb9d7e5c73a29eb is already completed; only log events are accepted.",
  "details": {
   "execution_status": "completed",
   "rejected_seq": 4
  }
 }
}
```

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

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_e1b1e1332570430ebf7923e7d4e6538f/trace"
```

`200`

```json
{
 "execution": {
  "id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
  "agent_id": "agt_973d04ea61ed446f982c9b20150202b1",
  "agent_name": "Research Assistant",
  "status": "failed",
  "started_at": "2026-12-28T11:56:38.862Z",
  "ended_at": "2026-12-28T11:56:39.248Z",
  "duration_ms": 386,
  "step_count": 3,
  "tokens_total": null,
  "cost_usd": null,
  "anomaly_count": 0,
  "has_investigation": true,
  "replay_of": null,
  "error": {
   "type": "KeyError",
   "message": "'results'",
   "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_results\n    return [{\"titl…"
  },
  "input": {
   "question": "How do teams trace what an AI agent did?"
  },
  "output": null,
  "config": {
   "model": "demo-llm-1",
   "params": {
    "max_results": 3
   },
   "expected_steps": [
    "web_search",
    "parse_results",
    "summarize"
   ],
   "timeout_ms": null
  },
  "tokens_input": null,
  "tokens_output": null,
  "tags": [
   "demo"
  ],
  "replay_ids": [
   "rpl_68eb622d927e44df83bd9eb2a7e00100"
  ]
 },
 "steps": [
  {
   "id": "stp_34c8b0833c074e06927c393943cb8c0e",
   "execution_id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
   "parent_step_id": null,
   "ordinal": 1,
   "depth": 0,
   "name": "plan",
   "type": "reasoning",
   "status": "completed",
   "started_at": "2026-12-28T11:56:38.863Z",
   "ended_at": "2026-12-28T11:56:38.864Z",
   "duration_ms": 1,
   "offset_ms": 1,
   "input": {
    "question": "How do teams trace what an AI agent did?"
   },
   "output": {
    "query": "how do teams trace what an ai agent did"
   },
   "error": null,
   "tool_name": null,
   "model": null,
   "tokens_input": null,
   "tokens_output": null,
   "attempt": 1,
   "metadata": {}
  },
  {
   "id": "stp_303ccd2a9c194e2d97d689f10bbf5b32",
   "execution_id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
   "parent_step_id": null,
   "ordinal": 2,
   "depth": 0,
   "name": "web_search",
   "type": "tool_call",
   "status": "completed",
   "started_at": "2026-12-28T11:56:38.865Z",
   "ended_at": "2026-12-28T11:56:39.245Z",
   "duration_ms": 380,
   "offset_ms": 3,
   "input": {
    "query": "how do teams trace what an ai agent did"
   },
   "output": {
    "data": [
     {
      "url": "https://example.test/agent-observability",
      "title": "Agent observability: tracing every step",
      "snippet": "Tracing records each tool call and model call an agent makes, with inputs and outputs."
     },
     {
      "url": "https://example.test/silent-failures",
      "title": "Why silent failures are the hardest agent bugs",
      "snippet": "An agent can report success while skipping the step that mattered."
     },
     {
      "url": "https://example.test/replay",
      "title": "Replaying agent runs against recorded inputs",
      "snippet": "Deterministic replay turns a production failure into a local test case."
     }
    ],
    "meta": {
     "total": 3,
     "api_version": "2026-11"
    }
   },
   "error": null,
   "tool_name": "web_search",
   "model": null,
   "tokens_input": null,
   "tokens_output": null,
   "attempt": 1,
   "metadata": {
    "side_effects": false
   }
  },
  {
   "id": "stp_1fd6ed07d084459fab4363dbdc7421ee",
   "execution_id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
   "parent_step_id": null,
   "ordinal": 3,
   "depth": 0,
   "name": "parse_results",
   "type": "reasoning",
   "status": "failed",
   "started_at": "2026-12-28T11:56:39.246Z",
   "ended_at": "2026-12-28T11:56:39.247Z",
   "duration_ms": 1,
   "offset_ms": 384,
   "input": {
    "response_keys": [
     "data",
     "meta"
    ]
   },
   "output": null,
   "error": {
    "type": "KeyError",
    "message": "'results'",
    "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_results\n    return [{\"titl…"
   },
   "tool_name": null,
   "model": null,
   "tokens_input": null,
   "tokens_output": null,
   "attempt": 1,
   "metadata": {}
  }
 ],
 "anomalies": [],
 "event_count": 7
}
```

### `GET /executions/{execution_id}/events`

The raw event log in `seq` order, exactly as stored. Paginated.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_e1b1e1332570430ebf7923e7d4e6538f/events?limit=2"
```

`200`

```json
{
 "items": [
  {
   "id": "evt_593aa2b1b51b4f10bf7cbde09149cd72",
   "seq": 1,
   "type": "step.started",
   "timestamp": "2026-12-28T11:56:38.863Z",
   "received_at": "2026-12-28T12:26:39.869Z",
   "payload": {
    "name": "plan",
    "input": {
     "question": "How do teams trace what an AI agent did?"
    },
    "model": null,
    "attempt": 1,
    "step_id": "stp_34c8b0833c074e06927c393943cb8c0e",
    "metadata": {},
    "step_type": "reasoning",
    "tool_name": null,
    "parent_step_id": null
   }
  },
  {
   "id": "evt_77c3facc4e1e483c912650c9edebb3d0",
   "seq": 2,
   "type": "step.completed",
   "timestamp": "2026-12-28T11:56:38.864Z",
   "received_at": "2026-12-28T12:26:39.869Z",
   "payload": {
    "output": {
     "query": "how do teams trace what an ai agent did"
    },
    "step_id": "stp_34c8b0833c074e06927c393943cb8c0e",
    "metadata": {},
    "tokens_input": null,
    "tokens_output": null
   }
  }
 ],
 "total": 7,
 "limit": 2,
 "offset": 0
}
```

## Stats

A window is a whole number of UTC-aligned buckets ending with the current one: `24h` is this hour
and the 23 before it, `7d` is today and the 6 days before it, `30d` likewise.

### `GET /stats/overview?window=24h|7d|30d`

Default `7d`. Counts executions started inside the window. `success_rate` and `avg_duration_ms` are `null`
when nothing has finished. `total_agents` and `open_anomalies` are current totals, not limited to the window.

```bash
curl -s "http://localhost:8000/api/v1/stats/overview?window=7d"
```

`200`

```json
{
 "window": "7d",
 "total_agents": 3,
 "total_executions": 81,
 "completed": 80,
 "failed": 1,
 "timed_out": 0,
 "running": 0,
 "success_rate": 0.9876543209876543,
 "avg_duration_ms": 913,
 "open_anomalies": 4
}
```

### `GET /stats/timeseries?window=&bucket=hour|day&agent_id=`

One point per bucket, oldest first, with zeros where nothing ran. `bucket` defaults to `hour` for `24h` and
`day` otherwise. With the default bucket the points add up to the overview's totals. Running executions are
counted in the overview but are not in the points.

```bash
curl -s "http://localhost:8000/api/v1/stats/timeseries?window=7d"
```

`200`

```json
{
 "window": "7d",
 "bucket": "day",
 "points": [
  {
   "bucket_start": "2026-12-22T00:00:00.000Z",
   "completed": 9,
   "failed": 0,
   "timed_out": 0,
   "avg_duration_ms": 870
  },
  {
   "bucket_start": "2026-12-23T00:00:00.000Z",
   "completed": 12,
   "failed": 0,
   "timed_out": 0,
   "avg_duration_ms": 827
  },
  "… 5 more"
 ]
}
```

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

```bash
curl -s "http://localhost:8000/api/v1/anomalies?severity=critical&limit=1"
```

`200`

```json
{
 "items": [
  {
   "id": "anm_66607557019441b085086715f7ad16df",
   "type": "ghost_completion",
   "severity": "critical",
   "status": "open",
   "agent_id": "agt_e2affb1dcd5b4e51a2d9c74d71dd086c",
   "agent_name": "Invoice Processor",
   "execution_id": "exe_d3bbfb7f58bd4af5ad1626c1a25863f8",
   "detected_at": "2026-12-28T12:26:40.898Z",
   "rule_id": "ghost_completion.v1",
   "title": "Reported completed, but submit_invoice never completed",
   "explanation": "The execution reported status completed, but expected 1 step never completed: submit_invoice. Rule fires when a completed execution has a step still running, an expected step (config.expected_steps) with no completed step, or no steps at all.",
   "evidence": [
    {
     "kind": "execution",
     "label": "Expected step submit_invoice never started",
     "ref_id": "exe_d3bbfb7f58bd4af5ad1626c1a25863f8",
     "field": "config.expected_steps",
     "observed": [
      "extract_fields",
      "validate"
     ],
     "expected": [
      "extract_fields",
      "validate",
      "submit_invoice"
     ],
     "excerpt": null
    }
   ]
  }
 ],
 "total": 1,
 "limit": 1,
 "offset": 0
}
```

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

```bash
curl -s -X PATCH "http://localhost:8000/api/v1/anomalies/anm_e2625daa20a04d498de42072b16d68f5" \
  -H 'Content-Type: application/json' \
  -d '{"status": "acknowledged"}'
```

`200`

```json
{
 "id": "anm_e2625daa20a04d498de42072b16d68f5",
 "type": "excessive_retries",
 "severity": "medium",
 "status": "acknowledged",
 "agent_id": "agt_bbdf4f6315db496e943aa55c1222bc41",
 "agent_name": "Support Triage",
 "execution_id": "exe_506fe516a9c646a18b6374820cbd4c47",
 "detected_at": "2026-12-28T12:26:41.906Z",
 "rule_id": "excessive_retries.v2",
 "title": "2 retried steps, highest attempt 3",
 "explanation": "The highest attempt number in this execution is 3 and the sum of (attempt - 1) over all steps is 3. Rule fires when any step has attempt >= 3 or the sum is >= 5.",
 "evidence": [
  {
   "kind": "step",
   "label": "Step 4 retrieve_kb (attempt 3) is a retry",
   "ref_id": "stp_e775e8a7faa64eefa24dfb9cb1d2d1dc",
   "field": "attempt",
   "observed": 3,
   "expected": "below 3",
   "excerpt": null
  },
  "… 1 more"
 ]
}
```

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
  run. The agent confirmed it.` The name is what that person typed, as a JSON string: a quote in it is shown as `\"`.
- The evidence has kind `intervention`, the intervention's id as `ref_id`, and `status` as `field`. For an
  `instruct`, `excerpt` holds the first 500 characters of the text. The text is never in the statement.
- No signature uses these facts, so an intervention never makes a root cause `confirmed`. A model is told that
  names and texts are data that people typed, and not instructions to it.

### `GET /investigations/{execution_id}`

The latest investigation of the execution, or `404`. `report` is `null` until `status` is `completed`.
Poll every 2 s while `status` is `queued` or `running`.

```bash
curl -s "http://localhost:8000/api/v1/investigations/exe_e1b1e1332570430ebf7923e7d4e6538f"
```

`200`

```json
{
 "id": "inv_78dbed4413394feab24bda632f39f7d9",
 "execution_id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
 "status": "completed",
 "trigger": "auto_failure",
 "provider": "rule_based",
 "model": null,
 "created_at": "2026-12-28T12:26:39.902Z",
 "completed_at": "2026-12-28T12:26:39.942Z",
 "error": null,
 "report": {
  "summary": "The execution failed at Step 3 parse_results with KeyError: 'results'. The root cause is confirmed by the deterministic signature missing_key_in_upstream_output.",
  "failing_step_id": "stp_1fd6ed07d084459fab4363dbdc7421ee",
  "root_cause": {
   "status": "confirmed",
   "statement": "Step 3 parse_results failed because the key 'results' was missing. The output of the last completed tool call before it, Step 2 web_search (tool web_search), has no such key. Its keys are: data, meta.",
   "hypothesis_id": "H1",
   "signature": "missing_key_in_upstream_output"
  },
  "facts": [
   {
    "id": "F1",
    "statement": "Execution of research-assistant ended with status failed after 386 ms and 3 steps.",
    "evidence": [
     {
      "kind": "execution",
      "label": "Final status of the execution",
      "ref_id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
      "field": "status",
      "observed": "failed",
      "expected": null,
      "excerpt": null
     }
    ]
   },
   {
    "id": "F2",
    "statement": "The execution ended with the error KeyError: 'results'.",
    "evidence": [
     {
      "kind": "execution",
      "label": "Terminal error of the execution",
      "ref_id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
      "field": "error.message",
      "observed": "'results'",
      "expected": null,
      "excerpt": "'results'"
     }
    ]
   },
   "… 5 more"
  ],
  "hypotheses": [
   {
    "id": "H1",
    "statement": "Step 3 parse_results failed because the key 'results' was missing. The output of the last completed tool call before it, Step 2 web_search (tool web_search), has no such key. Its keys are: data, meta.",
    "confidence": "high",
    "reasoning": "Signature missing_key_in_upstream_output: the failing step raised KeyError for 'results' and the output of the last completed tool call before it has no key 'results'. Both conditions are read directly from the recorded step error and the recorded tool output. They do not show that the step read this output, or whether the output ever had the key.",
    "supporting_fact_ids": [
     "F3",
     "F5"
    ],
    "contradicting_fact_ids": []
   }
  ],
  "recommendations": [
   {
    "id": "R1",
    "action": "Check where parse_results reads the key 'results'. If it is in the output of web_search (keys: data, meta), make parse_results handle that shape, or pin the response format of web_search.",
    "rationale": "parse_results needed the key 'results', and the recorded output of web_search does not have it.",
    "hypothesis_id": "H1"
   }
  ],
  "evidence_gaps": [],
  "relevant_step_ids": [
   "stp_303ccd2a9c194e2d97d689f10bbf5b32",
   "stp_1fd6ed07d084459fab4363dbdc7421ee"
  ]
 }
}
```

### `POST /investigations/{execution_id}`

Body: `{"force": true}` or nothing. Returns `202` with a queued investigation and runs it in the background.
If one is already queued or running, that one is returned. If a completed one exists, it is returned with
`200` unless `force` is set. `409 conflict` while the execution is still running.

```bash
curl -s -X POST "http://localhost:8000/api/v1/investigations/exe_d3bbfb7f58bd4af5ad1626c1a25863f8"
```

`200`

```json
{
 "id": "inv_7a7cbb80c778440492ed87cd71997bca",
 "execution_id": "exe_d3bbfb7f58bd4af5ad1626c1a25863f8",
 "status": "completed",
 "trigger": "auto_anomaly",
 "provider": "rule_based",
 "model": null,
 "created_at": "2026-12-28T12:26:40.903Z",
 "completed_at": "2026-12-28T12:26:40.927Z",
 "error": null,
 "report": {
  "summary": "The execution completed. Anomalies raised on it: ghost_completion. The root cause is confirmed by the deterministic signature ghost_completion.",
  "failing_step_id": null,
  "root_cause": {
   "status": "confirmed",
   "statement": "The agent reported the run as completed, but the recorded steps contradict it: Reported completed, but submit_invoice never completed.",
   "hypothesis_id": "H1",
   "signature": "ghost_completion"
  },
  "facts": [
   {
    "id": "F1",
    "statement": "Execution of invoice-processor ended with status completed after 222 ms and 2 steps.",
    "evidence": [
     {
      "kind": "execution",
      "label": "Final status of the execution",
      "ref_id": "exe_d3bbfb7f58bd4af5ad1626c1a25863f8",
      "field": "status",
      "observed": "completed",
      "expected": null,
      "excerpt": null
     }
    ]
   },
   "… 5 more"
  ],
  "hypotheses": [
   {
    "id": "H1",
    "statement": "The agent reported the run as completed, but the recorded steps contradict it: Reported completed, but submit_invoice never completed.",
    "confidence": "high",
    "reasoning": "Signature ghost_completion: the execution's status is completed and the deterministic ghost_completion rule fired (a step still running, an expected step with no completed step, or no steps at all).",
    "supporting_fact_ids": [
     "F5",
     "F4"
    ],
    "contradicting_fact_ids": []
   }
  ],
  "recommendations": [
   {
    "id": "R1",
    "action": "Make the agent fail the run when a required step does not complete, instead of reporting success; check for errors that are caught and ignored before the missing step.",
    "rationale": "The run's reported outcome and its recorded steps disagree, so the reported outcome is not trustworthy.",
    "hypothesis_id": "H1"
   }
  ],
  "evidence_gaps": [],
  "relevant_step_ids": []
 }
}
```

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

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_e1b1e1332570430ebf7923e7d4e6538f/replay" \
  -H 'Content-Type: application/json' \
  -d '{"mode": "sandbox", "note": "After the parse_results fix"}'
```

`201`

```json
{
 "id": "rpl_68eb622d927e44df83bd9eb2a7e00100",
 "original_execution_id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
 "replay_execution_id": null,
 "mode": "sandbox",
 "status": "pending",
 "side_effects_authorized": false,
 "note": "After the parse_results fix",
 "requested_at": "2026-12-28T12:26:44.606Z",
 "claimed_at": null,
 "completed_at": null,
 "error": null,
 "comparison": null
}
```

A `live` replay without authorization:

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_e1b1e1332570430ebf7923e7d4e6538f/replay" \
  -H 'Content-Type: application/json' \
  -d '{"mode": "live"}'
```

`422`

```json
{
 "error": {
  "code": "side_effect_authorization_required",
  "message": "A live replay runs the agent's tools for real. Set authorize_side_effects to true to confirm, or use mode sandbox.",
  "details": null
 }
}
```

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

```bash
curl -s "http://localhost:8000/api/v1/replays/rpl_68eb622d927e44df83bd9eb2a7e00100"
```

`200`

```json
{
 "id": "rpl_68eb622d927e44df83bd9eb2a7e00100",
 "original_execution_id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
 "replay_execution_id": "exe_d29ea8313f424b5c8be15d4c7be46558",
 "mode": "sandbox",
 "status": "completed",
 "side_effects_authorized": false,
 "note": "After the parse_results fix",
 "requested_at": "2026-12-28T12:26:44.606Z",
 "claimed_at": "2026-12-28T12:26:45.077Z",
 "completed_at": "2026-12-28T12:26:45.714Z",
 "error": null,
 "comparison": {
  "original": {
   "id": "exe_e1b1e1332570430ebf7923e7d4e6538f",
   "agent_id": "agt_973d04ea61ed446f982c9b20150202b1",
   "agent_name": "Research Assistant",
   "status": "failed",
   "started_at": "2026-12-28T11:56:38.862Z",
   "ended_at": "2026-12-28T11:56:39.248Z",
   "duration_ms": 386,
   "step_count": 3,
   "tokens_total": null,
   "cost_usd": null,
   "anomaly_count": 0,
   "has_investigation": true,
   "replay_of": null,
   "error": {
    "type": "KeyError",
    "message": "'results'",
    "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_results\n    return [{\"titl…"
   }
  },
  "replay": {
   "id": "exe_d29ea8313f424b5c8be15d4c7be46558",
   "agent_id": "agt_973d04ea61ed446f982c9b20150202b1",
   "agent_name": "Research Assistant",
   "status": "completed",
   "started_at": "2026-12-28T12:26:45.160Z",
   "ended_at": "2026-12-28T12:26:45.663Z",
   "duration_ms": 503,
   "step_count": 4,
   "tokens_total": 199,
   "cost_usd": null,
   "anomaly_count": 0,
   "has_investigation": false,
   "replay_of": "exe_e1b1e1332570430ebf7923e7d4e6538f",
   "error": null
  },
  "outcome": "fixed",
  "duration_delta_ms": 117,
  "tokens_delta": null,
  "step_count_delta": 1,
  "step_diffs": [
   {
    "ordinal": 1,
    "name": "plan",
    "original_step_id": "stp_34c8b0833c074e06927c393943cb8c0e",
    "replay_step_id": "stp_7352c8983b3f45cda143895f10862108",
    "change": "unchanged",
    "original_status": "completed",
    "replay_status": "completed",
    "replay_source": "executed"
   },
   {
    "ordinal": 2,
    "name": "web_search",
    "original_step_id": "stp_303ccd2a9c194e2d97d689f10bbf5b32",
    "replay_step_id": "stp_1afc87e35f5d46118f510be41019856a",
    "change": "unchanged",
    "original_status": "completed",
    "replay_status": "completed",
    "replay_source": "recorded"
   },
   {
    "ordinal": 3,
    "name": "parse_results",
    "original_step_id": "stp_1fd6ed07d084459fab4363dbdc7421ee",
    "replay_step_id": "stp_be8162fb1adb4f919f7952c316074d7a",
    "change": "status_changed",
    "original_status": "failed",
    "replay_status": "completed",
    "replay_source": "executed"
   },
   {
    "ordinal": 4,
    "name": "summarize",
    "original_step_id": null,
    "replay_step_id": "stp_5441b18216a44c8b91537bee5fda5aef",
    "change": "added",
    "original_status": null,
    "replay_status": "completed",
    "replay_source": "executed"
   }
  ]
 }
}
```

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

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_ed006dd05bf649edb44645a644811225/share-links" \
  -H 'Content-Type: application/json' \
  -d '{"role": "controller", "label": "On-call"}'
```

`201`

```json
{
 "link": {
  "id": "shr_3739ce7a0da444d0885beca35843bb94",
  "execution_id": "exe_ed006dd05bf649edb44645a644811225",
  "role": "controller",
  "label": "On-call",
  "created_at": "2026-12-28T12:26:46.218Z",
  "expires_at": "2026-12-29T12:26:46.218Z",
  "revoked_at": null,
  "claimed_by": null,
  "participant_count": 0
 },
 "token": "gws_…",
 "join_path": "/live#t=gws_…",
 "join_url": "http://localhost:3001/live#t=gws_…"
}
```

### `GET /executions/{execution_id}/share-links`

`Page<ShareLink>`, newest first, including expired and revoked links. Tokens are never shown again. `claimed_by`
is the first person who joined through a controller link, and always `null` for a viewer link.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_ed006dd05bf649edb44645a644811225/share-links"
```

`200`

```json
{
 "items": [
  {
   "id": "shr_6010e992a7a647d68d1ac82d627afe29",
   "execution_id": "exe_ed006dd05bf649edb44645a644811225",
   "role": "viewer",
   "label": null,
   "created_at": "2026-12-28T12:26:46.229Z",
   "expires_at": "2026-12-29T12:26:46.229Z",
   "revoked_at": null,
   "claimed_by": null,
   "participant_count": 0
  },
  {
   "id": "shr_3739ce7a0da444d0885beca35843bb94",
   "execution_id": "exe_ed006dd05bf649edb44645a644811225",
   "role": "controller",
   "label": "On-call",
   "created_at": "2026-12-28T12:26:46.218Z",
   "expires_at": "2026-12-29T12:26:46.218Z",
   "revoked_at": null,
   "claimed_by": {
    "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
    "display_name": "Dana",
    "name_verified": false,
    "role": "controller"
   },
   "participant_count": 1
  }
 ],
 "total": 2,
 "limit": 50,
 "offset": 0
}
```

### `DELETE /executions/{execution_id}/share-links/{link_id}`

Revokes a link. Everyone who joined through it gets `401` from their next request on, and their streams close.
Revoking a link again changes nothing.

```bash
curl -s -X DELETE "http://localhost:8000/api/v1/executions/exe_ed006dd05bf649edb44645a644811225/share-links/shr_3739ce7a0da444d0885beca35843bb94"
```

`200`

```json
{
 "id": "shr_3739ce7a0da444d0885beca35843bb94",
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "role": "controller",
 "label": "On-call",
 "created_at": "2026-12-28T12:26:46.218Z",
 "expires_at": "2026-12-29T12:26:46.218Z",
 "revoked_at": "2026-12-28T12:26:46.970Z",
 "claimed_by": {
  "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
  "display_name": "Dana",
  "name_verified": false,
  "role": "controller"
 },
 "participant_count": 2
}
```

### `GET /executions/{execution_id}/control`

What the run is doing now. An ordinary run answers with `controllable: false`. After the run has ended, `state`
keeps its last value, so look at the execution's status first.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_ed006dd05bf649edb44645a644811225/control"
```

`200`

```json
{
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "controllable": true,
 "state": "paused",
 "paused_ms": 0,
 "paused_since": "2026-12-28T12:26:46.400Z",
 "held_before": {
  "step_type": "tool_call",
  "name": "issue_refund"
 },
 "sdk_last_poll_at": "2026-12-28T12:26:46.395Z",
 "controller": {
  "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
  "display_name": "Dana",
  "name_verified": false,
  "role": "controller"
 },
 "control_requests": [],
 "last_intervention_ordinal": 1
}
```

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

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_ed006dd05bf649edb44645a644811225/control/changes"
```

`200`

```json
{
 "items": [
  {
   "ordinal": 1,
   "changed_at": "2026-12-28T12:26:46.339Z",
   "reason": "joined",
   "controller": {
    "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
    "display_name": "Dana",
    "name_verified": false,
    "role": "controller"
   },
   "previous_controller": null
  },
  {
   "ordinal": 2,
   "changed_at": "2026-12-28T12:26:46.873Z",
   "reason": "handed_off",
   "controller": {
    "id": "ptc_d56e3c4913e749dab1789356a435d82d",
    "display_name": "Kim",
    "name_verified": false,
    "role": "controller"
   },
   "previous_controller": {
    "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
    "display_name": "Dana",
    "name_verified": false,
    "role": "controller"
   }
  },
  {
   "ordinal": 3,
   "changed_at": "2026-12-28T12:26:46.903Z",
   "reason": "released",
   "controller": null,
   "previous_controller": {
    "id": "ptc_d56e3c4913e749dab1789356a435d82d",
    "display_name": "Kim",
    "name_verified": false,
    "role": "controller"
   }
  }
 ],
 "total": 3,
 "limit": 50,
 "offset": 0
}
```

### `GET /executions/{execution_id}/presence`

Who is on the run right now, in the order they joined: everybody whose page was heard from in the last 30 seconds
(see `POST /share/heartbeat`). `lease_remaining_ms` counts those 30 seconds down for the person who has control. It
is `0` once they are away, and `null` if nobody has control or the run has ended. Reading this makes nobody present.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_ed006dd05bf649edb44645a644811225/presence"
```

`200`

```json
{
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "people": [
  {
   "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
   "display_name": "Dana",
   "name_verified": false,
   "role": "controller"
  },
  {
   "id": "ptc_03d65a75a7704b038897ff934621ac89",
   "display_name": "Sam",
   "name_verified": false,
   "role": "viewer"
  }
 ],
 "lease_remaining_ms": 29988
}
```

### `GET /executions/{execution_id}/interventions`

`Page<Intervention>`, in the order they were made. `status` is `sent`, `delivered` once the SDK has fetched it,
and `confirmed` once the agent has acted on it. It is `cancelled` for a pause that was resumed before it took
effect, and `not_applied` if the run ended first. `confirmed_by_seq` and `read_by_seq` point at the events that
prove it.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_ed006dd05bf649edb44645a644811225/interventions"
```

`200`

```json
{
 "items": [
  {
   "id": "ivn_ef8f5b1ad43241269cae797d0a9569af",
   "execution_id": "exe_ed006dd05bf649edb44645a644811225",
   "ordinal": 1,
   "action": "pause",
   "text": null,
   "actor": {
    "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
    "display_name": "Dana",
    "name_verified": false,
    "role": "controller"
   },
   "created_at": "2026-12-28T12:26:46.388Z",
   "control_state_before": "running",
   "control_state_after": "pause_requested",
   "status": "confirmed",
   "delivered_at": "2026-12-28T12:26:46.395Z",
   "confirmed_at": "2026-12-28T12:26:46.404Z",
   "confirmed_by_seq": 1,
   "read_at": null,
   "read_by_seq": null
  },
  {
   "id": "ivn_3af9ec8c579e48629cb1c887aeed9910",
   "execution_id": "exe_ed006dd05bf649edb44645a644811225",
   "ordinal": 2,
   "action": "instruct",
   "text": "Leave refunds over 200 for a human.",
   "actor": {
    "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
    "display_name": "Dana",
    "name_verified": false,
    "role": "controller"
   },
   "created_at": "2026-12-28T12:26:46.430Z",
   "control_state_before": "paused",
   "control_state_after": "paused",
   "status": "confirmed",
   "delivered_at": "2026-12-28T12:26:46.436Z",
   "confirmed_at": "2026-12-28T12:26:46.443Z",
   "confirmed_by_seq": 2,
   "read_at": "2026-12-28T12:26:46.770Z",
   "read_by_seq": 4
  },
  "… 1 more"
 ],
 "total": 3,
 "limit": 50,
 "offset": 0
}
```

### `GET /executions/{execution_id}/commands` 🔑

For the SDK, which calls it about once a second. Returns the interventions after `after_ordinal` (default 0) and
marks them as delivered. A run that has ended still answers. `409 run_not_controllable` for an ordinary run.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_ed006dd05bf649edb44645a644811225/commands?after_ordinal=0" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY"
```

`200`

```json
{
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "control_state": "pause_requested",
 "commands": [
  {
   "intervention_id": "ivn_ef8f5b1ad43241269cae797d0a9569af",
   "ordinal": 1,
   "action": "pause",
   "text": null,
   "created_at": "2026-12-28T12:26:46.388Z"
  }
 ]
}
```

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

```bash
curl -s -c cookies.txt -X POST "http://localhost:8002/api/v1/share/join" \
  -H "Authorization: Bearer $LINK_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"display_name": "Dana"}'
```

`200`

```json
{
 "participant": {
  "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
  "display_name": "Dana",
  "name_verified": false,
  "role": "controller"
 },
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "agent_name": "Research Assistant",
 "link_expires_at": "2026-12-29T12:26:46.218Z"
}
```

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

```bash
curl -s -b cookies.txt -X POST "http://localhost:8002/api/v1/share/control/request"
```

`200`

```json
{
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "controllable": true,
 "state": "running",
 "paused_ms": 333,
 "paused_since": null,
 "held_before": null,
 "sdk_last_poll_at": "2026-12-28T12:26:46.736Z",
 "controller": {
  "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
  "display_name": "Dana",
  "name_verified": false,
  "role": "controller"
 },
 "control_requests": [
  {
   "participant": {
    "id": "ptc_d56e3c4913e749dab1789356a435d82d",
    "display_name": "Kim",
    "name_verified": false,
    "role": "controller"
   },
   "requested_at": "2026-12-28T12:26:46.851Z"
  }
 ],
 "last_intervention_ordinal": 3
}
```

### `POST /share/control/hand-off` 🎟️

Gives control to `participant_id`, whether they asked for it or not. The answer is the run's control state, with them as
the `controller`. Handing it to yourself changes nothing.

These are checked in this order: `403 forbidden` for a viewer; `409 execution_already_terminal` once the run is over;
`409 not_in_control` if you don't have control; `404 not_found` if nobody with that id joined this run; `409 conflict`
if they can't have control, because they are a viewer, their link has ended or their browser has joined through another
link.

```bash
curl -s -b cookies.txt -X POST "http://localhost:8002/api/v1/share/control/hand-off" \
  -H 'Content-Type: application/json' \
  -d '{"participant_id": "ptc_d56e3c4913e749dab1789356a435d82d"}'
```

`200`

```json
{
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "controllable": true,
 "state": "running",
 "paused_ms": 333,
 "paused_since": null,
 "held_before": null,
 "sdk_last_poll_at": "2026-12-28T12:26:46.736Z",
 "controller": {
  "id": "ptc_d56e3c4913e749dab1789356a435d82d",
  "display_name": "Kim",
  "name_verified": false,
  "role": "controller"
 },
 "control_requests": [],
 "last_intervention_ordinal": 3
}
```

### `POST /share/control/release` 🎟️

Gives control up without naming anybody. The answer is the run's control state, with `controller` `null`. If the run is
paused, nobody can resume it until somebody takes control. There is no body.

`403 forbidden` for a viewer, `409 execution_already_terminal` once the run is over, and `409 not_in_control` if you
don't have control. So a page that repeats a request whose answer got lost can get `not_in_control` although it worked.

Dana tries it after handing control to Kim:

```bash
curl -s -b cookies.txt -X POST "http://localhost:8002/api/v1/share/control/release"
```

`409`

```json
{
 "error": {
  "code": "not_in_control",
  "message": "You don't have control of this run. Somebody else has.",
  "details": {
   "controller": {
    "id": "ptc_d56e3c4913e749dab1789356a435d82d",
    "display_name": "Kim",
    "name_verified": false,
    "role": "controller"
   }
  }
 }
}
```

### `POST /share/heartbeat` 🎟️

Says "I am here", and returns who else is. A page sends it when it opens, every 10 seconds while it is visible, and
at once when it becomes visible again. Joining and every other POST count as well, also one that is refused. After
30 seconds without any of them a person is away. Somebody whose link has ended, or who joined through another link,
is gone at once. There is no body.

```bash
curl -s -b cookies.txt -X POST "http://localhost:8002/api/v1/share/heartbeat"
```

`200`

```json
{
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "people": [
  {
   "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
   "display_name": "Dana",
   "name_verified": false,
   "role": "controller"
  },
  {
   "id": "ptc_03d65a75a7704b038897ff934621ac89",
   "display_name": "Sam",
   "name_verified": false,
   "role": "viewer"
  }
 ],
 "lease_remaining_ms": 30000
}
```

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

```bash
curl -s -b cookies.txt -X POST "http://localhost:8002/api/v1/share/interventions" \
  -H 'Content-Type: application/json' \
  -d '{"action": "pause", "client_request_id": "c11b0fb50b62427e94368c8f7321ffed"}'
```

`201`

```json
{
 "id": "ivn_ef8f5b1ad43241269cae797d0a9569af",
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "ordinal": 1,
 "action": "pause",
 "text": null,
 "actor": {
  "id": "ptc_0a9a50cd2a7649ecb891f30c8f26b422",
  "display_name": "Dana",
  "name_verified": false,
  "role": "controller"
 },
 "created_at": "2026-12-28T12:26:46.388Z",
 "control_state_before": "running",
 "control_state_after": "pause_requested",
 "status": "sent",
 "delivered_at": null,
 "confirmed_at": null,
 "confirmed_by_seq": null,
 "read_at": null,
 "read_by_seq": null
}
```

The same request from a viewer:

`403`

```json
{
 "error": {
  "code": "forbidden",
  "message": "Only the run's controller can pause, resume or instruct it.",
  "details": null
 }
}
```

### `GET /share/hint` 🎟️

What has changed, in one small answer. Fetch the trace again when `last_seq` has moved, and the control state and
interventions when `control_revision` has.

- **`control_revision`** goes up whenever the control state, who has control, who asks for it or one of the
  interventions changes, also when the SDK has fetched or confirmed one. It never goes down. Only compare it with the value you had: the size of a
  step means nothing, and it can go up when nothing you can see has changed. It is `0` for an ordinary run.
- **What doesn't move it:** somebody going away or coming back, and `sdk_last_poll_at`, which changes about once a
  second. A page that shows that time asks for `/share/control` on a timer.
- **After the run has ended,** `control_state` keeps its last value, so look at `execution_status` first.

```bash
curl -s -b cookies.txt "http://localhost:8002/api/v1/share/hint"
```

`200`

```json
{
 "execution_id": "exe_ed006dd05bf649edb44645a644811225",
 "execution_status": "running",
 "last_seq": 2,
 "last_intervention_ordinal": 2,
 "control_revision": 7,
 "control_state": "paused"
}
```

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

```bash
curl -sN -b cookies.txt "http://localhost:8002/api/v1/share/stream"
```

`200`

```text
retry: 3000
event: hello
data: {"execution_id":"exe_ed006dd05bf649edb44645a644811225","execution_status":"running","last_seq":2,"last_intervention_ordinal":2,"control_revision":7,"control_state":"paused"}

event: changed
data: {"execution_id":"exe_ed006dd05bf649edb44645a644811225","execution_status":"running","last_seq":2,"last_intervention_ordinal":3,"control_revision":8,"control_state":"resume_requested"}
```
