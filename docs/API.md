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
cd backend && uv run uvicorn app.share_gateway:app --port 8002
```

## Conventions

| Concern | Rule |
|---|---|
| Keys | `snake_case` in both directions |
| Ids | Opaque strings: a prefix (`agt_`, `exe_`, `stp_`, `evt_`, `anm_`, `inv_`, `rpl_`, `shr_`, `ptc_`, `ivn_`) and 32 hex characters |
| Timestamps | ISO 8601, UTC, milliseconds, `Z`: `2026-11-14T10:32:05.123Z`. Requests may use any UTC offset; epoch numbers and times without an offset are rejected |
| Durations | Integer milliseconds, in fields ending `_ms` |
| Missing values | A field with no value is `null`; it is never left out. Unknown tokens and cost are `null`, never `0` |
| Pagination | `limit` (default 50, max 200) and `offset` (default 0). Lists return `{items, total, limit, offset}`; `total` counts all matches |
| Sorting | `sort=field` or `sort=-field` (descending). Unknown values sort last in both directions |
| Large payloads | Any `input`, `output` or `metadata` over 64 KB is stored as `{"_truncated": true, "original_bytes": <int>, "preview": "<first 2000 chars>"}`. Error messages, stack traces and log messages over 64 KB stay strings, cut to 64 KB with a `[truncated: N bytes in total]` note |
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
| 404 | `not_found` | Unknown id, or unknown route |
| 409 | `execution_already_terminal` | A new non-log event for an execution that has ended; any event on the `seq` that the run's timeout took; a controller link or an intervention for one |
| 409 | `controller_link_exists` | The run already has an active controller link |
| 409 | `controller_link_claimed` | Somebody else has already joined through this controller link |
| 409 | `run_not_controllable` | Run control on an execution that was not started with `controllable: true` |
| 409 | `invalid_control_transition` | For example, resuming a run that is not paused |
| 409 | `conflict` | Investigating or replaying an execution that is still running; claiming a replay that is no longer pending |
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
 "id": "agt_a9f9e275429640a6a89b7072364f2cd7",
 "name": "Research Assistant",
 "slug": "research-assistant",
 "description": "Answers a question from web search results.",
 "framework": "custom",
 "metadata": {},
 "created_at": "2026-12-27T16:45:18.418Z",
 "stats": {
  "total_executions": 26,
  "completed": 25,
  "failed": 1,
  "timed_out": 0,
  "running": 0,
  "success_rate": 0.9615384615384616,
  "avg_duration_ms": 809,
  "open_anomalies": 0,
  "last_execution": {
   "id": "exe_e28657e215614f088fc16beff34a3a29",
   "agent_id": "agt_a9f9e275429640a6a89b7072364f2cd7",
   "agent_name": "Research Assistant",
   "status": "failed",
   "started_at": "2026-12-27T16:15:18.411Z",
   "ended_at": "2026-12-27T16:15:18.797Z",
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
    "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_…"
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
   "id": "agt_baba2d33d33b495194fe38eead7f2a02",
   "name": "Invoice Processor",
   "slug": "invoice-processor",
   "description": "Extracts invoice fields, validates them and submits the invoice for payment.",
   "framework": "custom",
   "metadata": {},
   "created_at": "2026-12-27T16:45:19.159Z",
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
     "id": "exe_ffaad5cba9d34afb9aa70a201ec6c8f2",
     "agent_id": "agt_baba2d33d33b495194fe38eead7f2a02",
     "agent_name": "Invoice Processor",
     "status": "completed",
     "started_at": "2026-12-27T16:25:18.411Z",
     "ended_at": "2026-12-27T16:25:18.633Z",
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

`config.expected_steps` lists step names that must complete for the run to count as done (the ghost-completion
rule). `config.timeout_ms` is how long the run may send nothing before it is timed out (default 300000).

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"agent_id": "agt_a9f9e275429640a6a89b7072364f2cd7", "input": {"question": "How do teams trace what an AI agent did?"}, "config": {"model": "demo-llm-1", "expected_steps": ["web_search"]}, "tags": ["docs"], "started_at": "2026-12-27T16:45:19.532Z"}'
```

`201`

```json
{
 "id": "exe_2db9afa947314eb0809130339a82a19a",
 "agent_id": "agt_a9f9e275429640a6a89b7072364f2cd7",
 "agent_name": "Research Assistant",
 "status": "running",
 "started_at": "2026-12-27T16:45:19.532Z",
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
   "id": "exe_e28657e215614f088fc16beff34a3a29",
   "agent_id": "agt_a9f9e275429640a6a89b7072364f2cd7",
   "agent_name": "Research Assistant",
   "status": "failed",
   "started_at": "2026-12-27T16:15:18.411Z",
   "ended_at": "2026-12-27T16:15:18.797Z",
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
    "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_…"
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
- When Ghostwatch times a run out, its `execution.timed_out` event takes the next free `seq`. An agent that was only
  slow uses that `seq` for its own next event. That event is refused with the same `409`, even if it is a `log`, and
  is not stored. `details.rejected_seq` says which one it was. Later `log` events are stored.
- The SDK then drops what was refused, logs one warning, and goes on sending only log lines.
- A terminal event sets `ended_at`, `duration_ms` (from the client's timestamps, never negative), token
  totals and cost, runs the anomaly rules, and queues an investigation if the run failed, timed out, or raised an
  anomaly of `high` severity or above. Steps still running at that point are left running: that is evidence.

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_2db9afa947314eb0809130339a82a19a/events" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"events": [{"seq": 1, "type": "step.started", "timestamp": "2026-12-27T16:45:19.542Z", "payload": {"step_id": "stp_89b238f78d9b4192a02145edd5c820bd", "name": "web_search", "step_type": "tool_call", "tool_name": "web_search", "input": {"query": "agent tracing"}}}, {"seq": 2, "type": "step.completed", "timestamp": "2026-12-27T16:45:19.912Z", "payload": {"step_id": "stp_89b238f78d9b4192a02145edd5c820bd", "output": {"results": [], "total": 0}}}, {"seq": 3, "type": "execution.completed", "timestamp": "2026-12-27T16:45:19.932Z", "payload": {"output": {"answer": "…"}}}]}'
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
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_2db9afa947314eb0809130339a82a19a/events" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"events": [{"seq": 1, "type": "step.started", "timestamp": "2026-12-27T16:45:19.542Z", "payload": {"step_id": "stp_89b238f78d9b4192a02145edd5c820bd", "name": "web_search", "step_type": "tool_call", "tool_name": "web_search", "input": {"query": "agent tracing"}}}, {"seq": 2, "type": "step.completed", "timestamp": "2026-12-27T16:45:19.912Z", "payload": {"step_id": "stp_89b238f78d9b4192a02145edd5c820bd", "output": {"results": [], "total": 0}}}, {"seq": 3, "type": "execution.completed", "timestamp": "2026-12-27T16:45:19.932Z", "payload": {"output": {"answer": "…"}}}]}'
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
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_2db9afa947314eb0809130339a82a19a/events" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"events": [{"seq": 4, "type": "step.started", "timestamp": "2026-12-27T16:45:20.432Z", "payload": {"step_id": "stp_8cdf4e3159a54a1f9b6b2baa98ac1ceb", "name": "late", "step_type": "custom"}}]}'
```

`409`

```json
{
 "error": {
  "code": "execution_already_terminal",
  "message": "Execution exe_2db9afa947314eb0809130339a82a19a is already completed; only log events are accepted.",
  "details": {
   "execution_status": "completed",
   "rejected_seq": 4
  }
 }
}
```

## Traces

### `GET /executions/{execution_id}/trace`

The execution, its steps as a flat list sorted by `ordinal`, the anomalies raised on it, and `event_count`.
Build the tree from `parent_step_id`. `depth` and `offset_ms` (start relative to the execution's start) are
computed by the backend. A step whose parent is not in the execution is laid out as a root. Every step of a
replay's execution has `metadata.replay_source` (see Replays).

This is the schema-change failure from the demo: `web_search` returned `data` and `meta`, and
`parse_results` asked for `results`.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_e28657e215614f088fc16beff34a3a29/trace"
```

`200`

```json
{
 "execution": {
  "id": "exe_e28657e215614f088fc16beff34a3a29",
  "agent_id": "agt_a9f9e275429640a6a89b7072364f2cd7",
  "agent_name": "Research Assistant",
  "status": "failed",
  "started_at": "2026-12-27T16:15:18.411Z",
  "ended_at": "2026-12-27T16:15:18.797Z",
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
   "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_…"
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
   "rpl_cafebbc46ba44f68bc806bdc2929fa9f"
  ]
 },
 "steps": [
  {
   "id": "stp_962883254a53464a859757677fffc889",
   "execution_id": "exe_e28657e215614f088fc16beff34a3a29",
   "parent_step_id": null,
   "ordinal": 1,
   "depth": 0,
   "name": "plan",
   "type": "reasoning",
   "status": "completed",
   "started_at": "2026-12-27T16:15:18.412Z",
   "ended_at": "2026-12-27T16:15:18.413Z",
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
   "id": "stp_31de3575128a4ad9b57b44e03b86ad25",
   "execution_id": "exe_e28657e215614f088fc16beff34a3a29",
   "parent_step_id": null,
   "ordinal": 2,
   "depth": 0,
   "name": "web_search",
   "type": "tool_call",
   "status": "completed",
   "started_at": "2026-12-27T16:15:18.414Z",
   "ended_at": "2026-12-27T16:15:18.794Z",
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
   "id": "stp_63ad3d6161484522b89dd656bbc6c931",
   "execution_id": "exe_e28657e215614f088fc16beff34a3a29",
   "parent_step_id": null,
   "ordinal": 3,
   "depth": 0,
   "name": "parse_results",
   "type": "reasoning",
   "status": "failed",
   "started_at": "2026-12-27T16:15:18.795Z",
   "ended_at": "2026-12-27T16:15:18.796Z",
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
    "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_…"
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
curl -s "http://localhost:8000/api/v1/executions/exe_e28657e215614f088fc16beff34a3a29/events?limit=2"
```

`200`

```json
{
 "items": [
  {
   "id": "evt_acfa9eea8ee44c98a21bb539f1062bc1",
   "seq": 1,
   "type": "step.started",
   "timestamp": "2026-12-27T16:15:18.412Z",
   "received_at": "2026-12-27T16:45:19.135Z",
   "payload": {
    "name": "plan",
    "input": {
     "question": "How do teams trace what an AI agent did?"
    },
    "model": null,
    "attempt": 1,
    "step_id": "stp_962883254a53464a859757677fffc889",
    "metadata": {},
    "step_type": "reasoning",
    "tool_name": null,
    "parent_step_id": null
   }
  },
  {
   "id": "evt_414bed6d82854c24934c07f1a26d0625",
   "seq": 2,
   "type": "step.completed",
   "timestamp": "2026-12-27T16:15:18.413Z",
   "received_at": "2026-12-27T16:45:19.135Z",
   "payload": {
    "output": {
     "query": "how do teams trace what an ai agent did"
    },
    "step_id": "stp_962883254a53464a859757677fffc889",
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
 "open_anomalies": 3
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
   "bucket_start": "2026-12-21T00:00:00.000Z",
   "completed": 6,
   "failed": 0,
   "timed_out": 0,
   "avg_duration_ms": 857
  },
  {
   "bucket_start": "2026-12-22T00:00:00.000Z",
   "completed": 12,
   "failed": 0,
   "timed_out": 0,
   "avg_duration_ms": 829
  },
  "… 5 more"
 ]
}
```

## Anomalies

Eight deterministic rules run when an execution ends: `duration_spike`, `token_spike`,
`repeated_tool_failure`, `excessive_retries`, `repeated_timeouts`, `ghost_completion`, `stale_execution`,
`unexpected_pattern`. Their thresholds are constants in `backend/app/services/anomaly/thresholds.py`.

- The baseline is the agent's last 20 completed executions that are not replays and that nobody has intervened in.
  Rules that need it are skipped below 5 runs.
- `explanation` states the observed value, the baseline figures and the threshold formula.
- Every `evidence` item points at a stored step or execution through `ref_id` and copies the value found there.
- `stale_execution` is raised by a background sweeper: a running execution that sends no event for
  `config.timeout_ms` is timed out through an appended `execution.timed_out` event. While a run is being held by a
  pause, its SDK's command polls count as signs of life too.
- `duration_spike` leaves out the time a run was paused and, for runs that people can join, the time before the first
  step, when they are still joining. The baseline leaves out that wait too.
- `rule_id` names the version of the rule. `duration_spike` is at `.v3` and `stale_execution` at `.v2`, because of runs
  that people can join and pause. An agent without such runs gets the same results as with `.v1`. The other rules are
  at `.v1`.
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
   "id": "anm_2610c3fba5744f1d9addc86ef5fde206",
   "type": "ghost_completion",
   "severity": "critical",
   "status": "open",
   "agent_id": "agt_baba2d33d33b495194fe38eead7f2a02",
   "agent_name": "Invoice Processor",
   "execution_id": "exe_ffaad5cba9d34afb9aa70a201ec6c8f2",
   "detected_at": "2026-12-27T16:45:20.010Z",
   "rule_id": "ghost_completion.v1",
   "title": "Reported completed, but submit_invoice never completed",
   "explanation": "The execution reported status completed, but expected 1 step never completed: submit_invoice. Rule fires when a completed execution has a step still running, an expected step (config.expected_steps) with no completed step, or no steps at all.",
   "evidence": [
    {
     "kind": "execution",
     "label": "Expected step submit_invoice never started",
     "ref_id": "exe_ffaad5cba9d34afb9aa70a201ec6c8f2",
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

Body: `{"status": "open" | "acknowledged" | "resolved"}`. Returns the anomaly. Only the status can be changed,
and any status may follow any other, so a resolved anomaly can be reopened. Only `open` anomalies count
towards `open_anomalies` and towards an agent's `health`.

```bash
curl -s -X PATCH "http://localhost:8000/api/v1/anomalies/anm_4b0854e14dff4facb3b0d546e060ce34" \
  -H 'Content-Type: application/json' \
  -d '{"status": "acknowledged"}'
```

`200`

```json
{
 "id": "anm_4b0854e14dff4facb3b0d546e060ce34",
 "type": "excessive_retries",
 "severity": "medium",
 "status": "acknowledged",
 "agent_id": "agt_8537e9ef21cd44dea1e2c6fb4078a2cb",
 "agent_name": "Support Triage",
 "execution_id": "exe_0bdba0ef5aae45a5ad63b2705afc5f1e",
 "detected_at": "2026-12-27T16:45:20.854Z",
 "rule_id": "excessive_retries.v1",
 "title": "2 retried steps, highest attempt 3",
 "explanation": "The highest attempt number in this execution is 3 and the sum of (attempt - 1) over all steps is 3. Rule fires when any step has attempt >= 3 or the sum is >= 5.",
 "evidence": [
  {
   "kind": "step",
   "label": "Step 4 retrieve_kb (attempt 3) is a retry",
   "ref_id": "stp_5e3bae2322744b36b94cf83067893f3c",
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
  (`missing_key_in_upstream_output`, `retry_exhaustion`, `tool_http_error`, `timeout_in_step`,
  `ghost_completion`). A model's hypothesis is `probable` at most. With no signature and no surviving
  hypothesis it is `insufficient_evidence`.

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
curl -s "http://localhost:8000/api/v1/investigations/exe_e28657e215614f088fc16beff34a3a29"
```

`200`

```json
{
 "id": "inv_a947bb3e512d47b0bcd1d6138a0b39b8",
 "execution_id": "exe_e28657e215614f088fc16beff34a3a29",
 "status": "completed",
 "trigger": "auto_failure",
 "provider": "rule_based",
 "model": null,
 "created_at": "2026-12-27T16:45:19.148Z",
 "completed_at": "2026-12-27T16:45:19.168Z",
 "error": null,
 "report": {
  "summary": "The execution failed at Step 3 parse_results with KeyError: 'results'. The root cause is confirmed by the deterministic signature missing_key_in_upstream_output.",
  "failing_step_id": "stp_63ad3d6161484522b89dd656bbc6c931",
  "root_cause": {
   "status": "confirmed",
   "statement": "Step 3 parse_results read the key 'results', which the output of Step 2 web_search (tool web_search) does not contain. That output's keys are: data, meta.",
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
      "ref_id": "exe_e28657e215614f088fc16beff34a3a29",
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
      "ref_id": "exe_e28657e215614f088fc16beff34a3a29",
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
    "statement": "Step 3 parse_results read the key 'results', which the output of Step 2 web_search (tool web_search) does not contain. That output's keys are: data, meta.",
    "confidence": "high",
    "reasoning": "Signature missing_key_in_upstream_output: the failing step raised KeyError for 'results' and the nearest preceding tool output has no key 'results'. Both conditions are read directly from the recorded step error and the recorded tool output.",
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
    "action": "Make parse_results handle the response shape web_search now returns (keys: data, meta), or pin the response format of web_search.",
    "rationale": "parse_results indexes the key 'results' directly, and the tool's output no longer has it.",
    "hypothesis_id": "H1"
   }
  ],
  "evidence_gaps": [],
  "relevant_step_ids": [
   "stp_31de3575128a4ad9b57b44e03b86ad25",
   "stp_63ad3d6161484522b89dd656bbc6c931"
  ]
 }
}
```

### `POST /investigations/{execution_id}`

Body: `{"force": true}` or nothing. Returns `202` with a queued investigation and runs it in the background.
If one is already queued or running, that one is returned. If a completed one exists, it is returned with
`200` unless `force` is set. `409 conflict` while the execution is still running.

```bash
curl -s -X POST "http://localhost:8000/api/v1/investigations/exe_ffaad5cba9d34afb9aa70a201ec6c8f2"
```

`200`

```json
{
 "id": "inv_10fa041e9ddd4dc0b1016b2ca516f820",
 "execution_id": "exe_ffaad5cba9d34afb9aa70a201ec6c8f2",
 "status": "completed",
 "trigger": "auto_anomaly",
 "provider": "rule_based",
 "model": null,
 "created_at": "2026-12-27T16:45:20.013Z",
 "completed_at": "2026-12-27T16:45:20.033Z",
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
      "ref_id": "exe_ffaad5cba9d34afb9aa70a201ec6c8f2",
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
  - A call the original never made runs for real only if it is a model call or a tool declared
    `side_effects=False`. Any other tool is blocked: its step fails with error type
    `SandboxRecordingMissing`. A tool that does not declare `side_effects` counts as having them.
- **`live`**: every tool runs for real. It is refused unless the request says `authorize_side_effects: true`.

Every step of a replay's execution carries `metadata.replay_source`:

| `replay_source` | Meaning |
|---|---|
| `recorded` | Served from the original run's recording; nothing was called |
| `executed` | Ran for real in this replay |
| `blocked` | Not recorded and not safe to run in a sandbox; the step failed without calling the tool |

### `POST /executions/{execution_id}/replay`

| Body field | Type | Notes |
|---|---|---|
| `mode` | `sandbox` or `live` | Required |
| `authorize_side_effects` | boolean | Required to be the JSON value `true` for `live`; ignored for `sandbox` |
| `note` | string or null | Optional, shown with the replay |

Returns `201` with the replay in status `pending`. `409 conflict` while the execution is still running.

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_e28657e215614f088fc16beff34a3a29/replay" \
  -H 'Content-Type: application/json' \
  -d '{"mode": "sandbox", "note": "After the parse_results fix"}'
```

`201`

```json
{
 "id": "rpl_cafebbc46ba44f68bc806bdc2929fa9f",
 "original_execution_id": "exe_e28657e215614f088fc16beff34a3a29",
 "replay_execution_id": null,
 "mode": "sandbox",
 "status": "pending",
 "side_effects_authorized": false,
 "note": "After the parse_results fix",
 "requested_at": "2026-12-27T16:45:21.557Z",
 "claimed_at": null,
 "completed_at": null,
 "error": null,
 "comparison": null
}
```

A `live` replay without authorization:

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_e28657e215614f088fc16beff34a3a29/replay" \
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
curl -s "http://localhost:8000/api/v1/replays/rpl_cafebbc46ba44f68bc806bdc2929fa9f"
```

`200`

```json
{
 "id": "rpl_cafebbc46ba44f68bc806bdc2929fa9f",
 "original_execution_id": "exe_e28657e215614f088fc16beff34a3a29",
 "replay_execution_id": "exe_1ef282599d7d43dd8929acbafc1fd720",
 "mode": "sandbox",
 "status": "completed",
 "side_effects_authorized": false,
 "note": "After the parse_results fix",
 "requested_at": "2026-12-27T16:45:21.557Z",
 "claimed_at": "2026-12-27T16:45:22.093Z",
 "completed_at": "2026-12-27T16:45:22.652Z",
 "error": null,
 "comparison": {
  "original": {
   "id": "exe_e28657e215614f088fc16beff34a3a29",
   "agent_id": "agt_a9f9e275429640a6a89b7072364f2cd7",
   "agent_name": "Research Assistant",
   "status": "failed",
   "started_at": "2026-12-27T16:15:18.411Z",
   "ended_at": "2026-12-27T16:15:18.797Z",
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
    "stacktrace": "Traceback (most recent call last):\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 63, in run\n    sources = parse_results(payload)\n  File \"/path/to/ghostwatch/demo/agents/research_assistant.py\", line 49, in parse_…"
   }
  },
  "replay": {
   "id": "exe_1ef282599d7d43dd8929acbafc1fd720",
   "agent_id": "agt_a9f9e275429640a6a89b7072364f2cd7",
   "agent_name": "Research Assistant",
   "status": "completed",
   "started_at": "2026-12-27T16:45:22.106Z",
   "ended_at": "2026-12-27T16:45:22.606Z",
   "duration_ms": 500,
   "step_count": 4,
   "tokens_total": 199,
   "cost_usd": null,
   "anomaly_count": 0,
   "has_investigation": false,
   "replay_of": "exe_e28657e215614f088fc16beff34a3a29",
   "error": null
  },
  "outcome": "fixed",
  "duration_delta_ms": 114,
  "tokens_delta": null,
  "step_count_delta": 1,
  "step_diffs": [
   {
    "ordinal": 1,
    "name": "plan",
    "original_step_id": "stp_962883254a53464a859757677fffc889",
    "replay_step_id": "stp_397aaf5a12cd44f58393edeb883aa438",
    "change": "unchanged",
    "original_status": "completed",
    "replay_status": "completed",
    "replay_source": "executed"
   },
   {
    "ordinal": 2,
    "name": "web_search",
    "original_step_id": "stp_31de3575128a4ad9b57b44e03b86ad25",
    "replay_step_id": "stp_3cd9d8a1c9514c419c8997264f5336c4",
    "change": "unchanged",
    "original_status": "completed",
    "replay_status": "completed",
    "replay_source": "recorded"
   },
   {
    "ordinal": 3,
    "name": "parse_results",
    "original_step_id": "stp_63ad3d6161484522b89dd656bbc6c931",
    "replay_step_id": "stp_6a8335fe52be4455a1458f2c933c50fc",
    "change": "status_changed",
    "original_status": "failed",
    "replay_status": "completed",
    "replay_source": "executed"
   },
   {
    "ordinal": 4,
    "name": "summarize",
    "original_step_id": null,
    "replay_step_id": "stp_a6614bacb9dd4a548d8b038b64410adc",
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
so on), `input`, `output` and `error`. The worker then starts an execution with `replay_of` and `replay_id` set
and sends its events as usual; when that execution ends, the replay becomes `completed`.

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
| `role` | `viewer` or `controller` | Required. Any number of people can use a viewer link, on any run. A controller link belongs to the first person who joins through it; a run has at most one active controller link, must be controllable and must still be running |
| `label` | string or null | Optional, shown in the list of links |
| `expires_in_ms` | integer | Optional, default 24 hours, at most 7 days |

`token` is in this response only; Ghostwatch stores a hash of it. `join_path` carries it in the fragment, so a
browser never sends it when it loads the page. `join_url` is `join_path` on `SHARE_PUBLIC_ORIGIN`, or `null` if
that is not set.

```bash
curl -s -X POST "http://localhost:8000/api/v1/executions/exe_899562f940d94b41a9c6f9288d7ab8f3/share-links" \
  -H 'Content-Type: application/json' \
  -d '{"role": "controller", "label": "On-call"}'
```

`201`

```json
{
 "link": {
  "id": "shr_39e71017d00d436c8e60b188f64d9704",
  "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
  "role": "controller",
  "label": "On-call",
  "created_at": "2026-12-27T16:45:22.981Z",
  "expires_at": "2026-12-28T16:45:22.981Z",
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

`Page<ShareLink>`, newest first, including expired and revoked links. Tokens are never shown again.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_899562f940d94b41a9c6f9288d7ab8f3/share-links"
```

`200`

```json
{
 "items": [
  {
   "id": "shr_20ae5af48ef74327a9cf9658792e1523",
   "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
   "role": "viewer",
   "label": null,
   "created_at": "2026-12-27T16:45:22.995Z",
   "expires_at": "2026-12-28T16:45:22.995Z",
   "revoked_at": null,
   "claimed_by": null,
   "participant_count": 0
  },
  {
   "id": "shr_39e71017d00d436c8e60b188f64d9704",
   "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
   "role": "controller",
   "label": "On-call",
   "created_at": "2026-12-27T16:45:22.981Z",
   "expires_at": "2026-12-28T16:45:22.981Z",
   "revoked_at": null,
   "claimed_by": {
    "id": "ptc_0d06235f6534413ba2655b4662a8da0c",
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
curl -s -X DELETE "http://localhost:8000/api/v1/executions/exe_899562f940d94b41a9c6f9288d7ab8f3/share-links/shr_39e71017d00d436c8e60b188f64d9704"
```

`200`

```json
{
 "id": "shr_39e71017d00d436c8e60b188f64d9704",
 "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
 "role": "controller",
 "label": "On-call",
 "created_at": "2026-12-27T16:45:22.981Z",
 "expires_at": "2026-12-28T16:45:22.981Z",
 "revoked_at": "2026-12-27T16:45:23.624Z",
 "claimed_by": {
  "id": "ptc_0d06235f6534413ba2655b4662a8da0c",
  "display_name": "Dana",
  "name_verified": false,
  "role": "controller"
 },
 "participant_count": 1
}
```

### `GET /executions/{execution_id}/control`

What the run is doing now. An ordinary run answers with `controllable: false`. After the run has ended, `state`
keeps its last value, so look at the execution's status first.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_899562f940d94b41a9c6f9288d7ab8f3/control"
```

`200`

```json
{
 "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
 "controllable": true,
 "state": "paused",
 "paused_ms": 0,
 "paused_since": "2026-12-27T16:45:23.141Z",
 "held_before": {
  "step_type": "tool_call",
  "name": "issue_refund"
 },
 "sdk_last_poll_at": "2026-12-27T16:45:23.134Z",
 "controller": {
  "id": "ptc_0d06235f6534413ba2655b4662a8da0c",
  "display_name": "Dana",
  "name_verified": false,
  "role": "controller"
 },
 "control_requests": [],
 "last_intervention_ordinal": 1
}
```

### `GET /executions/{execution_id}/presence`

Who is on the run right now, in the order they joined: everybody whose page was heard from in the last 30 seconds
(see `POST /share/heartbeat`). `lease_remaining_ms` counts those 30 seconds down for the person who has control. It
is `0` once they are away, and `null` if nobody has control or the run has ended. Reading this makes nobody present.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_899562f940d94b41a9c6f9288d7ab8f3/presence"
```

`200`

```json
{
 "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
 "people": [
  {
   "id": "ptc_0d06235f6534413ba2655b4662a8da0c",
   "display_name": "Dana",
   "name_verified": false,
   "role": "controller"
  },
  {
   "id": "ptc_b9ac2e9add124b018c3939d413487508",
   "display_name": "Sam",
   "name_verified": false,
   "role": "viewer"
  }
 ],
 "lease_remaining_ms": 29985
}
```

### `GET /executions/{execution_id}/interventions`

`Page<Intervention>`, in the order they were made. `status` is `sent`, `delivered` once the SDK has fetched it,
and `confirmed` once the agent has acted on it. It is `cancelled` for a pause that was resumed before it took
effect, and `not_applied` if the run ended first. `confirmed_by_seq` and `read_by_seq` point at the events that
prove it.

```bash
curl -s "http://localhost:8000/api/v1/executions/exe_899562f940d94b41a9c6f9288d7ab8f3/interventions"
```

`200`

```json
{
 "items": [
  {
   "id": "ivn_f6b47102edda485dbe589c898abf2676",
   "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
   "ordinal": 1,
   "action": "pause",
   "text": null,
   "actor": {
    "id": "ptc_0d06235f6534413ba2655b4662a8da0c",
    "display_name": "Dana",
    "name_verified": false,
    "role": "controller"
   },
   "created_at": "2026-12-27T16:45:23.128Z",
   "control_state_before": "running",
   "control_state_after": "pause_requested",
   "status": "confirmed",
   "delivered_at": "2026-12-27T16:45:23.134Z",
   "confirmed_at": "2026-12-27T16:45:23.144Z",
   "confirmed_by_seq": 1,
   "read_at": null,
   "read_by_seq": null
  },
  {
   "id": "ivn_7dcd362565324276b23097421bd8d881",
   "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
   "ordinal": 2,
   "action": "instruct",
   "text": "Leave refunds over 200 for a human.",
   "actor": {
    "id": "ptc_0d06235f6534413ba2655b4662a8da0c",
    "display_name": "Dana",
    "name_verified": false,
    "role": "controller"
   },
   "created_at": "2026-12-27T16:45:23.166Z",
   "control_state_before": "paused",
   "control_state_after": "paused",
   "status": "confirmed",
   "delivered_at": "2026-12-27T16:45:23.171Z",
   "confirmed_at": "2026-12-27T16:45:23.178Z",
   "confirmed_by_seq": 2,
   "read_at": "2026-12-27T16:45:23.517Z",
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
curl -s "http://localhost:8000/api/v1/executions/exe_899562f940d94b41a9c6f9288d7ab8f3/commands?after_ordinal=0" \
  -H "Authorization: Bearer $GHOSTWATCH_API_KEY"
```

`200`

```json
{
 "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
 "control_state": "pause_requested",
 "commands": [
  {
   "intervention_id": "ivn_f6b47102edda485dbe589c898abf2676",
   "ordinal": 1,
   "action": "pause",
   "text": null,
   "created_at": "2026-12-27T16:45:23.128Z"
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

### `POST /share/join`

`Authorization: Bearer <link token>`, and a body with `display_name` (1 to 40 characters). Names are typed by the
people themselves and never checked, so `name_verified` is always `false`. A browser that joins again through the
same link gets its old seat back, with the name it had. A browser has one seat, so joining through another link
gives up the one it had.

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
  "id": "ptc_0d06235f6534413ba2655b4662a8da0c",
  "display_name": "Dana",
  "name_verified": false,
  "role": "controller"
 },
 "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
 "agent_name": "Research Assistant",
 "link_expires_at": "2026-12-28T16:45:22.981Z"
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

As in `GET /executions/{execution_id}/control`.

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
 "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
 "people": [
  {
   "id": "ptc_0d06235f6534413ba2655b4662a8da0c",
   "display_name": "Dana",
   "name_verified": false,
   "role": "controller"
  },
  {
   "id": "ptc_b9ac2e9add124b018c3939d413487508",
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

For the controller. `201` with the intervention, always in status `sent`.

| Body field | Type | Notes |
|---|---|---|
| `action` | `pause`, `resume` or `instruct` | Required. `pause` needs a run that is `running`; `resume` one that is `pause_requested`, `paused` or `pause_expired`; `instruct` works in any state |
| `text` | string | Required for `instruct` (1 to 2000 characters), not allowed otherwise |
| `client_request_id` | string | Required, up to 100 characters. Sending the same one again returns the first intervention with `200` and does nothing else, so a retry is safe |

```bash
curl -s -b cookies.txt -X POST "http://localhost:8002/api/v1/share/interventions" \
  -H 'Content-Type: application/json' \
  -d '{"action": "pause", "client_request_id": "3ab90d9b0236426095da9c89b077b8c8"}'
```

`201`

```json
{
 "id": "ivn_f6b47102edda485dbe589c898abf2676",
 "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
 "ordinal": 1,
 "action": "pause",
 "text": null,
 "actor": {
  "id": "ptc_0d06235f6534413ba2655b4662a8da0c",
  "display_name": "Dana",
  "name_verified": false,
  "role": "controller"
 },
 "created_at": "2026-12-27T16:45:23.128Z",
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

- **`control_revision`** goes up whenever the control state, who has control or one of the interventions changes, also
  when the SDK has fetched or confirmed one. It never goes down. Only compare it with the value you had: the size of a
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
 "execution_id": "exe_899562f940d94b41a9c6f9288d7ab8f3",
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
reader's own link and for the controller's.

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
data: {"execution_id":"exe_899562f940d94b41a9c6f9288d7ab8f3","execution_status":"running","last_seq":2,"last_intervention_ordinal":2,"control_revision":7,"control_state":"paused"}

event: changed
data: {"execution_id":"exe_899562f940d94b41a9c6f9288d7ab8f3","execution_status":"running","last_seq":2,"last_intervention_ordinal":3,"control_revision":8,"control_state":"resume_requested"}
```

## Not implemented

In multiplayer M2 several people can hold controller links and hand control over. The rules are agreed
(`docs/MULTIPLAYER_PLAN.md`, section 10) but not built yet. These endpoints answer `404 not_found`:

| Endpoint | What it is for |
|---|---|
| `GET /executions/{execution_id}/control/changes` | Who got control of the run, when and why |
| `POST /share/control/request` 🎟️ | Asking for control, or taking it when the controller is away |
| `POST /share/control/hand-off` 🎟️ | Giving control to somebody else |
| `GET /share/control/changes` 🎟️ | The same list of changes, for the share page |

Until they are built:

- A run still has at most one active controller link, for one person: `409 controller_link_exists` and
  `409 controller_link_claimed`.
- `control_requests` is always empty, and nothing answers `409 not_in_control`.
- Nobody can take control from a controller who is away, also when `lease_remaining_ms` is `0`.
- A controller whose browser joins through another link is away at once, but stays the run's `controller`. Revoke
  their link to give control to somebody else.
