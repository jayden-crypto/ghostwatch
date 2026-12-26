# Ghostwatch API Contract — v1.4

**Status:** FROZEN for implementation. Changes only via the contract-change process in `CONTRIBUTING.md` (a PR touching only `contract/`, approved by both Jayden and Adit).

This file is the single source of truth for every byte that crosses the frontend/backend boundary. The backend (Jayden) implements it. The frontend (Adit) consumes it, first through mocks and then live. If code and this file disagree, the code is wrong.

---

## 0. Global conventions

| Concern | Rule |
|---|---|
| Base URL | `http://localhost:8000/api/v1`. Share API (§13): path prefix `/api/v1/share`, served by the **share gateway**, a separate backend process (default `http://127.0.0.1:8002`) that serves nothing else. That includes no `/docs`, `/redoc` or `/openapi.json`. Browsers reach it only on the origin of the page they're on: the frontend forwards `/api/v1/share/*` to the gateway. Share pages use relative URLs. |
| JSON key casing | `snake_case` everywhere, both directions. The frontend does **not** convert to camelCase. |
| IDs | Prefixed opaque strings: `agt_`, `exe_`, `stp_`, `evt_`, `anm_`, `inv_`, `rpl_`, `shr_` (share link), `ptc_` (participant), `ivn_` (intervention), followed by 32 lowercase hex chars (uuid4 hex). Example: `exe_3f9c2a7e1b4d4e0f9a8b7c6d5e4f3a2b`. Treat as opaque; never parse. |
| Timestamps | ISO 8601, UTC, millisecond precision, `Z` suffix: `"2026-11-14T10:32:05.123Z"`. Never local time, never epoch numbers. |
| Durations | Integer milliseconds, field names end in `_ms`. |
| Money | `cost_usd: number \| null`. `null` means "unknown" (no usage data or no pricing for that model). Never `0` as a stand-in for unknown. |
| Tokens | `integer \| null`. `null` = not reported. |
| Arbitrary payloads | Typed as `Json` (any JSON value). Any single payload field larger than 64 KB is stored truncated as `{"_truncated": true, "original_bytes": <int>, "preview": "<first 2000 chars>"}`. The frontend must render this marker explicitly ("Payload truncated — 182 KB"). |
| Nullability | Every field listed is always present in responses. Optional-ness is expressed as `null`, never by omitting the key. |
| Pagination | List endpoints take `limit` (default 50, max 200) and `offset` (default 0) and return `Page<T>`. |
| Sorting | `sort` query param, field name with optional `-` prefix for descending. Default per endpoint is stated below. |
| Auth (MVP) | Ingestion endpoints (marked 🔑) require `Authorization: Bearer <GHOSTWATCH_API_KEY>`. Dashboard endpoints are unauthenticated on localhost. This is a known MVP limitation and is documented in the README. Share API endpoints (🎟️) need the `gw_participant` cookie set by `POST /share/join`. `join` itself needs `Authorization: Bearer <share link token>`. Every 🎟️ endpoint is scoped to the one execution of the link it came from and takes no execution id. Missing, invalid, expired or revoked credentials → `401 unauthorized`. The 🔑 key and the 🎟️ cookie are never interchangeable. |
| CORS | Backend allows origin `http://localhost:3000`. The gateway sends no CORS headers; the share API is same-origin only. |

### Error format (every non-2xx response)

```json
{
  "error": {
    "code": "not_found",
    "message": "Execution exe_3f9c... does not exist.",
    "details": null
  }
}
```

| HTTP | `code` values |
|---|---|
| 400 | `bad_request` |
| 401 | `unauthorized` |
| 403 | `forbidden` (a viewer called a controller-only endpoint) |
| 404 | `not_found` |
| 409 | `conflict`, `execution_already_terminal`, `run_not_controllable`, `invalid_control_transition`, `not_in_control` (somebody with a controller link who doesn't have control of the run right now; `details.controller` is the `ParticipantRef` of who has, or null). `controller_link_exists` and `controller_link_claimed` stay valid codes, but nothing returns them since v1.4 |
| 422 | `validation_error` (`details` = list of `{loc, msg}`), `side_effect_authorization_required` |
| 500 | `internal_error` (never leak stack traces) |
| 503 | `llm_unavailable` (only from investigation endpoints, and only when the rule-based fallback is disabled) |

FastAPI's default 422 body must be overridden to match this shape.

---

## 1. Enums (exact string values)

```ts
type ExecutionStatus   = "running" | "completed" | "failed" | "timed_out";
type StepStatus        = "running" | "completed" | "failed";
type StepType          = "input" | "llm_call" | "tool_call" | "retrieval" | "reasoning" | "output" | "custom";
type Severity          = "low" | "medium" | "high" | "critical";
type AnomalyType       = "duration_spike" | "token_spike" | "repeated_tool_failure" | "excessive_retries"
                       | "repeated_timeouts" | "ghost_completion" | "stale_execution" | "unexpected_pattern";
type AnomalyStatus     = "open" | "acknowledged" | "resolved";
type AgentHealth       = "healthy" | "degraded" | "failing" | "idle";
type InvestigationStatus  = "queued" | "running" | "completed" | "failed";
type InvestigationTrigger = "manual" | "auto_failure" | "auto_anomaly";
type InvestigationProvider = "fable" | "rule_based";
type Confidence        = "low" | "medium" | "high";
type RootCauseStatus   = "confirmed" | "probable" | "insufficient_evidence";
type EvidenceKind      = "step" | "event" | "metric" | "baseline" | "execution" | "anomaly" | "intervention";
type ReplayMode        = "sandbox" | "live";
type ReplayStatus      = "pending" | "claimed" | "completed" | "failed";
type ReplayOutcome     = "same_failure" | "different_failure" | "fixed" | "regressed" | "both_succeeded" | "inconclusive";
type StepChange        = "unchanged" | "status_changed" | "output_changed" | "added" | "removed";
type ReplaySource      = "recorded" | "executed" | "blocked";
type EventType         = "step.started" | "step.completed" | "step.failed"
                       | "execution.completed" | "execution.failed" | "execution.timed_out" | "log"
                       | "control.paused" | "control.resumed" | "control.pause_expired"
                       | "control.instruction_received" | "control.instruction_read";
type ShareRole          = "viewer" | "controller";
type ControlState       = "running" | "pause_requested" | "paused" | "resume_requested" | "pause_expired";
type InterventionAction = "pause" | "resume" | "instruct";
type InterventionStatus = "sent" | "delivered" | "confirmed" | "cancelled" | "not_applied";
type PauseExpiryReason  = "max_pause" | "ghostwatch_unreachable";
type ControlChangeReason = "joined" | "taken" | "handed_off";
type StreamEventName    = "hello" | "changed" | "ping" | "end" | "revoked";
```

The frontend must handle every value in every enum (a badge, label and colour for each). No "other" fallbacks hiding unknown values. Log them to the console instead.

---

## 2. Shared types

```ts
type ID = string;
type Timestamp = string;
type Json = null | boolean | number | string | Json[] | { [k: string]: Json };

interface Page<T> { items: T[]; total: number; limit: number; offset: number; }

interface ErrorInfo {
  type: string;              // e.g. "KeyError", "HTTPError", "TimeoutError"
  message: string;
  stacktrace: string | null;
}

interface Evidence {
  kind: EvidenceKind;
  label: string;             // human-readable, e.g. "Tool output of web_search (attempt 1)"
  ref_id: ID | null;         // the step/event/execution/anomaly/intervention this points at; null for metric/baseline
  field: string | null;      // dotted path inside the referenced object, e.g. "output.data" or "error.message"
  observed: Json;            // what was actually seen
  expected: Json;            // threshold, baseline value or expected shape; null if not applicable
  excerpt: string | null;    // short verbatim excerpt (≤ 500 chars) copied from stored data, never paraphrased
}
```

**Evidence invariant:** `observed` and `excerpt` must be copied from stored data by backend code. They are never generated by an LLM. The frontend renders every `ref_id` that points at a step as a link that opens that step in the trace explorer.

---

## 3. Agents

```ts
interface AgentStats {
  total_executions: number;
  completed: number;
  failed: number;
  timed_out: number;
  running: number;
  success_rate: number | null;     // completed / (completed+failed+timed_out), 0..1; null if denominator is 0
  avg_duration_ms: number | null;  // over terminal executions
  open_anomalies: number;
  last_execution: ExecutionSummary | null;
  health: AgentHealth;
}

interface Agent {
  id: ID;
  name: string;              // "Research Assistant"
  slug: string;              // "research-assistant", unique, [a-z0-9-]+
  description: string | null;
  framework: string | null;  // "custom", "langgraph", ...
  metadata: { [k: string]: Json };
  created_at: Timestamp;
  stats: AgentStats;
}
```

**Health rule** (computed by the backend over the agent's last 20 terminal executions):
- `idle`: zero executions ever.
- `failing`: success_rate < 0.5 **or** any open `critical` anomaly.
- `degraded`: success_rate < 0.9 **or** any open `high` anomaly.
- `healthy`: otherwise.

| Method | Path | Body | Response |
|---|---|---|---|
| POST 🔑 | `/agents` | `{name, slug, description?, framework?, metadata?}` | `201 Agent` if created, `200 Agent` if the slug already exists (idempotent upsert; updates name/description/framework/metadata) |
| GET | `/agents` | — | `Page<Agent>`, default sort `name`. Query: `q` (name/slug contains), `health` |
| GET | `/agents/{agent_id}` | — | `Agent` |

---

## 4. Executions

```ts
interface ExecutionSummary {
  id: ID;
  agent_id: ID;
  agent_name: string;
  status: ExecutionStatus;
  started_at: Timestamp;
  ended_at: Timestamp | null;
  duration_ms: number | null;      // null while running
  step_count: number;
  tokens_total: number | null;
  cost_usd: number | null;
  anomaly_count: number;
  has_investigation: boolean;
  replay_of: ID | null;            // original execution id if this is a replay
  error: ErrorInfo | null;         // terminal error if failed / timed_out
}

interface ExecutionDetail extends ExecutionSummary {
  input: Json;
  output: Json;
  config: ExecutionConfig;
  tokens_input: number | null;
  tokens_output: number | null;
  tags: string[];
  replay_ids: ID[];                // replays created from this execution
}

interface ExecutionConfig {
  model: string | null;            // e.g. "claude-fable-5-2"
  params: { [k: string]: Json };   // temperature etc.
  expected_steps: string[] | null; // step names that must appear for a run to count as truly complete (ghost_completion rule)
  timeout_ms: number | null;       // stale_execution rule; default 300000 if null
  [k: string]: Json;               // free-form extras allowed
}
```

| Method | Path | Body | Response |
|---|---|---|---|
| POST 🔑 | `/executions` | `{agent_id, input, config, tags?, started_at?, replay_of?, replay_id?, controllable?}` | `201 ExecutionDetail` with `status: "running"` |
| GET | `/executions` | — | `Page<ExecutionSummary>` |
| GET | `/executions/{execution_id}` | — | `ExecutionDetail` |

`POST /executions`, run control:
- `controllable` (default `false`) marks a run that accepts pause, resume and instruct.
- Its SDK polls `GET /executions/{id}/commands` (§14).
- Replay executions are never controllable: `controllable: true` together with `replay_of` → `422 validation_error`.

`GET /executions` query params (all optional, combinable):
`agent_id`, `status` (comma-separated list), `started_after`, `started_before` (Timestamps), `min_duration_ms`, `max_duration_ms`, `has_anomaly` (`true|false`), `is_replay` (`true|false`), `replay_of` (ID), `q` (matches execution id prefix or agent name), `sort` (default `-started_at`; allowed `started_at`, `duration_ms`, `tokens_total`, `cost_usd`, each with optional `-`), `limit`, `offset`.

---

## 5. Event ingestion (the only way execution state changes)

Executions are event-sourced. The raw `events` table is append-only and is the evidentiary record. Steps and execution status are derived from events by the backend.

```ts
interface IngestEvent {
  seq: number;              // client-assigned, starts at 1, strictly increasing per execution. (execution_id, seq) is unique → duplicates are ignored, which makes retries safe.
  type: EventType;
  timestamp: Timestamp;     // client wall-clock time of the event
  payload: EventPayload;    // shape depends on type, see below
}
```

| `type` | `payload` |
|---|---|
| `step.started` | `{step_id: ID, parent_step_id: ID \| null, name: string, step_type: StepType, input: Json, tool_name: string \| null, model: string \| null, attempt: number (1-based, default 1), metadata: {...}}`. `step_id` is generated client-side by the SDK (`stp_` + uuid4 hex). |
| `step.completed` | `{step_id, output: Json, tokens_input: number \| null, tokens_output: number \| null, metadata: {...}}` |
| `step.failed` | `{step_id, error: ErrorInfo, output: Json}` |
| `execution.completed` | `{output: Json}` |
| `execution.failed` | `{error: ErrorInfo}` |
| `execution.timed_out` | `{}` |
| `log` | `{level: "debug"\|"info"\|"warning"\|"error", message: string, step_id: ID \| null}` |
| `control.paused` | `{intervention_id: ID, before: Checkpoint}` (§14). The agent started holding at this checkpoint. It is sent again, with the same pause id, if the agent holds again after an outage while the run is still paused. |
| `control.resumed` | `{intervention_id: ID, paused_ms: number}`. `paused_ms` is the length of the hold that just ended. It is 0 if the resume cancelled a pause that hadn't taken effect yet. |
| `control.pause_expired` | `{intervention_id: ID, reason: PauseExpiryReason, paused_ms: number}`. Carries the pause's id and ends the current hold, whose length is in `paused_ms`. From then on, steps without side effects continue and tools with side effects fail with error type `SideEffectBlocked` until a resume. |
| `control.instruction_received` | `{intervention_id: ID}` |
| `control.instruction_read` | `{intervention_ids: ID[]}`. The agent's code called `instructions()`. |

| Method | Path | Body | Response |
|---|---|---|---|
| POST 🔑 | `/executions/{execution_id}/events` | `{events: IngestEvent[]}` (1–500) | `202 {accepted: number, duplicates: number, execution_status: ExecutionStatus}` |

Processing rules:
1. Events in a batch are processed in `seq` order inside one DB transaction.
2. Duplicate `(execution_id, seq)` is counted in `duplicates` and skipped, not an error.
3. After a terminal `execution.*` event, further non-`log` events are rejected with `409 execution_already_terminal` for the whole batch.
4. A `step.completed`/`step.failed` for an unknown `step_id` gets `422 validation_error`.
5. On a terminal event, the backend synchronously: computes `ended_at`, `duration_ms`, token totals and cost, then runs the anomaly engine for that execution. If status is `failed` or `timed_out`, or any anomaly ≥ `high` was raised, it queues an investigation with trigger `auto_failure` / `auto_anomaly`.
6. Execution token totals = sum of step tokens (null if no step reported tokens).
7. `control.*` events never create steps and never change `status`.
   - They are accepted only for executions created with `controllable: true`, and only when every intervention id belongs to that execution and is of the right kind: a `pause` for `paused` and `pause_expired`, a `resume` for `resumed`, an `instruct` for `instruction_*`. Otherwise the batch gets `422 validation_error`.
8. Ingesting a `control.*` event sets the referenced intervention's `confirmed_at` and `confirmed_by_seq` from the first such event, or its `read_at` and `read_by_seq` for `instruction_read`. A `control.resumed` that cancelled a pause sets that pause's status to `cancelled`. It also sets the run's `ControlState`:
   - `paused` → `paused`
   - `resumed` → `running`
   - `pause_expired` → `pause_expired`
   - `instruction_*` → no state change
   - Exception: while the state is `resume_requested`, a `paused` or `pause_expired` that arrives late leaves it there. Only `resumed` ends it.

---

## 6. Traces

```ts
interface Step {
  id: ID;
  execution_id: ID;
  parent_step_id: ID | null;
  ordinal: number;          // 1-based order of step.started events within the execution
  depth: number;            // 0 for root steps; computed by backend from parent chain
  name: string;
  type: StepType;
  status: StepStatus;
  started_at: Timestamp;
  ended_at: Timestamp | null;
  duration_ms: number | null;
  offset_ms: number;        // started_at minus execution.started_at; for waterfall layout
  input: Json;
  output: Json;
  error: ErrorInfo | null;
  tool_name: string | null;
  model: string | null;
  tokens_input: number | null;
  tokens_output: number | null;
  attempt: number;
  metadata: { [k: string]: Json };
}

interface Trace {
  execution: ExecutionDetail;
  steps: Step[];            // sorted by ordinal; flat list, frontend builds the tree from parent_step_id
  anomalies: Anomaly[];     // anomalies attached to this execution
  event_count: number;
}
```

| Method | Path | Response |
|---|---|---|
| GET | `/executions/{execution_id}/trace` | `Trace` |
| GET | `/executions/{execution_id}/events` | `Page<{id, seq, type, timestamp, received_at, payload}>` sorted by `seq` (raw evidence view) |

---

## 7. Stats

| Method | Path | Response |
|---|---|---|
| GET | `/stats/overview?window=24h\|7d\|30d` (default `7d`) | `{window, total_agents, total_executions, completed, failed, timed_out, running, success_rate: number\|null, avg_duration_ms: number\|null, open_anomalies}` |
| GET | `/stats/timeseries?window=24h\|7d\|30d&bucket=hour\|day&agent_id=` | `{window, bucket, points: [{bucket_start: Timestamp, completed, failed, timed_out, avg_duration_ms: number\|null}]}`. Empty buckets are included with zeros, so charts never have gaps. |

---

## 8. Anomalies

```ts
interface Anomaly {
  id: ID;
  type: AnomalyType;
  severity: Severity;
  status: AnomalyStatus;
  agent_id: ID;
  agent_name: string;
  execution_id: ID | null;   // for agent-level anomalies such as repeated_timeouts: the most recent related execution; null only if none exists
  detected_at: Timestamp;
  rule_id: string;           // e.g. "duration_spike.v2"
  title: string;             // ≤ 80 chars: "Duration 4.2× above baseline"
  explanation: string;       // deterministic template text explaining why the rule fired, including the threshold
  evidence: Evidence[];      // ≥ 1 item, always
}
```

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/anomalies` | — | `Page<Anomaly>`, default sort `-detected_at`. Query: `agent_id`, `execution_id`, `type`, `severity` (comma list), `status` (comma list) |
| GET | `/anomalies/{anomaly_id}` | — | `Anomaly` |
| PATCH | `/anomalies/{anomaly_id}` | `{status: AnomalyStatus}` | `Anomaly` (P1) |

**Rules (v1, deterministic).** "Baseline" means the agent's last 20 **completed** executions, excluding the one being evaluated, excluding replays and excluding executions with at least one intervention (§14). Any rule that needs a baseline is skipped when there are fewer than 5 baseline runs (the backend logs the skip). Thresholds live in one backend config module so they are easy to show and tune.

| `type` | Fires when | Severity |
|---|---|---|
| `duration_spike` | `duration_ms − paused_ms − wait_ms > max(3 × baseline_median, 1.5 × baseline_p95)`, see below | medium; high if > 5× median |
| `token_spike` | `tokens_total > max(2 × baseline_median, baseline_p95)` | medium; high if > 4× median |
| `repeated_tool_failure` | same `tool_name` has ≥ 3 failed steps in one execution, **or** the agent's last 3 executions all failed on a step with the same `tool_name` | high |
| `excessive_retries` | any step has `attempt ≥ 3`, or the sum of `(attempt - 1)` over the execution is ≥ 5 | medium |
| `repeated_timeouts` | ≥ 3 of the agent's last 10 executions are `timed_out` (agent-level, `execution_id` = most recent one) | high |
| `ghost_completion` | status is `completed` **and** any of: a step is still `running`; `config.expected_steps` contains a name with no `completed` step; zero steps recorded | **critical** (Ghostwatch's signature detection: the agent says it finished but the evidence says it didn't) |
| `stale_execution` | status `running` with no event received for `config.timeout_ms` (default 300000). The backend sweeper marks it `timed_out` and records this anomaly. While a run is being held, its SDK's polls count too, see below. | high |
| `unexpected_pattern` | the execution's step-type signature (ordered list of `type:name`) contains a `tool_name` never seen in the baseline, **or** `step_count > 2 × baseline max step_count` | low |

`explanation` example (template-generated, never LLM): `"Execution took 41,250 ms. Baseline median for research-assistant is 9,800 ms over 20 runs (p95 12,400 ms). Rule fires above max(3× median, 1.5× p95) = 29,400 ms."`

**Runs that people can control (§14):**
- **`duration_spike` (rule id `duration_spike.v3`):** compares the time in which the agent could work, `duration_ms − paused_ms − wait_ms`, never less than 0.
  - `paused_ms` is `RunControl.paused_ms`.
  - `wait_ms` is the time from the run's start to the start of its first step, while people are still joining. A hold that ended in that time is already in `paused_ms`, so it is not part of `wait_ms`. A run without any step has `wait_ms` 0.
  - The baseline leaves out the `wait_ms` of its runs in the same way. They have no `paused_ms`, because runs with an intervention are not in it.
  - For runs that are not controllable, `paused_ms` and `wait_ms` are 0. An agent without controllable runs gets the same results as with v1 and v2 of the rule. For an agent with both kinds, the controllable runs in the baseline count without their wait, so its median can be lower than before.
  - The explanation names every part that is more than 0: "… of which 41,000 ms were paused and 95,000 ms were before its first step. Neither is counted." With one part: "… of which 95,000 ms were before its first step and are not counted." The evidence's `observed` is then `{duration_ms, paused_ms, wait_ms}` instead of a number.
  - Known limit: this rule no longer notices a controllable agent that is slow before its first step.
- **`stale_execution` (rule id `stale_execution.v2`):** while a run is really being held, a `GET /executions/{id}/commands` call from its SDK counts as a sign of life. That is from `control.paused` until `control.resumed` or `control.pause_expired`, whatever has been requested in between. The sweeper times the run out `timeout_ms` after the later of its last event and its last poll, and the evidence also has `last_poll_at`. For every other run, the rule is unchanged.
- **Blocked tools:** a tool call refused with `SideEffectBlocked` is a failed step, so it counts in `repeated_tool_failure` and `excessive_retries` like any other failure.

---

## 9. Investigations

The core intelligence feature. **Facts are computed by deterministic backend code. Hypotheses are proposed by the LLM, or by the rule-based fallback, and must cite facts.** The UI renders these as visually distinct sections.

```ts
interface Fact {
  id: string;                 // "F1", "F2", ... unique within a report
  statement: string;          // template-generated from stored data
  evidence: Evidence[];       // ≥ 1
}

interface Hypothesis {
  id: string;                 // "H1", ...
  statement: string;
  confidence: Confidence;
  reasoning: string;          // why the cited facts support this
  supporting_fact_ids: string[];    // ≥ 1, each must exist in facts
  contradicting_fact_ids: string[];
}

interface Recommendation {
  id: string;                 // "R1", ...
  action: string;
  rationale: string;
  hypothesis_id: string | null;
}

interface RootCause {
  status: RootCauseStatus;
  statement: string;
  hypothesis_id: string | null;     // null when status = "insufficient_evidence"
  signature: string | null;         // deterministic signature id when status = "confirmed", e.g. "missing_key_in_upstream_output"
}

interface InvestigationReport {
  summary: string;
  failing_step_id: ID | null;
  root_cause: RootCause;
  facts: Fact[];
  hypotheses: Hypothesis[];
  recommendations: Recommendation[];
  evidence_gaps: string[];          // what data would be needed to be more certain
  relevant_step_ids: ID[];
}

interface Investigation {
  id: ID;
  execution_id: ID;
  status: InvestigationStatus;
  trigger: InvestigationTrigger;
  provider: InvestigationProvider;
  model: string | null;             // "claude-fable-5-2" when provider = fable
  created_at: Timestamp;
  completed_at: Timestamp | null;
  error: ErrorInfo | null;
  report: InvestigationReport | null;   // non-null only when status = completed
}
```

**Honesty rules (enforced in backend code after the model responds):**
1. `root_cause.status = "confirmed"` may only be set by the deterministic signature matcher. If the model returns `confirmed`, the backend downgrades it to `probable`.
2. Any hypothesis citing a fact id that doesn't exist, or a step id that isn't in the trace, is dropped, and a note is appended to `evidence_gaps`.
3. If no hypothesis survives, `root_cause.status = "insufficient_evidence"`.
4. If the LLM call fails or no API key is configured, the `rule_based` provider produces the report (facts + signature-based hypotheses only). The report's `provider` field says so truthfully.

**Runs that people stepped into (§14).** The report has one fact for each intervention, oldest first, after the other facts. With more than 10, only the last 10 get one, and `evidence_gaps` says how many were left out.
- The statement says who asked for what, that the name is not verified, and what became of it, for example: `"Priya" (name not verified) asked to pause the run. The agent confirmed it.`
- The evidence has kind `intervention`, the intervention's id as `ref_id`, and `status` as `field`. For an `instruct`, `excerpt` holds the first 500 characters of the text. The text never appears in the statement.
- Names and instructions are typed by people outside. The LLM gets them marked as data, never as instructions to it.
- These facts are context. No signature uses them, so an intervention never makes a root cause `confirmed`.

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/investigations/{execution_id}` | `{force?: boolean}` | `202 Investigation` (status `queued`). If a completed one exists and `force` is not true, returns `200` with the existing one. |
| GET | `/investigations/{execution_id}` | — | latest `Investigation` for that execution, or `404` |
| GET | `/investigations` | — | `Page<Investigation>` (with `report`), default sort `-created_at`. Query: `status`, `agent_id` |

The frontend polls `GET /investigations/{execution_id}` every 2 s while the status is `queued` or `running`.

---

## 10. Replays

Replays re-run an execution with its recorded inputs. **Sandbox is the default. In sandbox mode every tool call and LLM call that the original execution recorded returns its recorded output, and no tool with side effects ever executes.** Replays are executed by the SDK worker process (the agent's code lives in the developer's process, not in the backend). The backend only coordinates.

**Calls the original never made.** A replay of a fixed agent gets further than the original did, so it reaches calls that have no recording. In sandbox mode such a call runs for real only if it is an LLM call or a tool declared `side_effects: false`. Any other tool is never executed and its step fails with error type `SandboxRecordingMissing`. A tool that does not declare `side_effects` counts as having them: unknown means unsafe.

**`metadata.replay_source`.** Every step of a replay execution carries `metadata.replay_source: ReplaySource`, so a reader can tell what really ran:
- `"recorded"`: the step is a tool or LLM call whose output was served from the original execution's recording. Nothing ran.
- `"executed"`: the step's code or call really ran in the replay (the agent's own steps always do; so do unrecorded calls that are allowed to run, and every call in live mode).
- `"blocked"`: a tool call that had no recording and was not allowed to run in sandbox. Nothing ran; the step is `failed`.

Steps of ordinary (non-replay) executions do not have this key. The frontend shows `replay_source` wherever it shows a replay's steps, so that an outcome of `fixed` can be checked against what was served from the recording and what ran live.

```ts
interface RecordedCall {
  step_name: string;
  step_type: StepType;
  tool_name: string | null;
  occurrence: number;       // 1-based index among calls with the same (step_type, tool_name or step_name)
  input: Json;
  output: Json;
  error: ErrorInfo | null;
}

interface ReplayBundle {
  original_execution: ExecutionDetail;
  recorded_calls: RecordedCall[];
}

interface StepDiff {
  ordinal: number;
  name: string;
  original_step_id: ID | null;
  replay_step_id: ID | null;
  change: StepChange;
  original_status: StepStatus | null;
  replay_status: StepStatus | null;
  replay_source: ReplaySource | null;  // metadata.replay_source of the replay step; null when there is no replay step
}

interface ReplayComparison {
  original: ExecutionSummary;
  replay: ExecutionSummary;
  outcome: ReplayOutcome;
  duration_delta_ms: number | null;
  tokens_delta: number | null;
  step_count_delta: number;
  step_diffs: StepDiff[];   // aligned by (ordinal, name)
}

interface Replay {
  id: ID;
  original_execution_id: ID;
  replay_execution_id: ID | null;
  mode: ReplayMode;
  status: ReplayStatus;
  side_effects_authorized: boolean;
  note: string | null;
  requested_at: Timestamp;
  claimed_at: Timestamp | null;
  completed_at: Timestamp | null;
  error: ErrorInfo | null;
  comparison: ReplayComparison | null;  // non-null once the replay execution is terminal
}
```

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/executions/{execution_id}/replay` | `{mode: ReplayMode, authorize_side_effects?: boolean, note?: string}` | `201 Replay` (status `pending`). `mode = "live"` without `authorize_side_effects: true` → `422 side_effect_authorization_required` |
| GET | `/replays` | — | `Page<Replay>`, default sort `-requested_at`. Query: `original_execution_id`, `status` |
| GET | `/replays/{replay_id}` | — | `Replay` |
| POST 🔑 | `/replays/{replay_id}/claim` | — | `200 {replay: Replay, bundle: ReplayBundle}`; `409 conflict` if already claimed |
| GET 🔑 | `/replays?status=pending` | — | used by the SDK worker to find work (same endpoint as above, works with or without the key) |

Lifecycle: `pending` → (worker claims) `claimed` → worker creates an execution with `replay_of` and `replay_id` and streams events → when that execution goes terminal, the backend sets the replay to `completed` and computes `comparison`. If the worker reports failure to start, the status is `failed` with `error`.

**Outcome rule:** original failed + replay completed = `fixed`; original completed + replay failed = `regressed`; both failed with the same failing step name and error type = `same_failure`; both failed otherwise = `different_failure`; both completed = `both_succeeded`; anything with `timed_out` or missing data = `inconclusive`.

---

## 11. Health

| Method | Path | Response |
|---|---|---|
| GET | `/health` | `{status: "ok", version: string, database: "ok" \| "error", llm_provider: InvestigationProvider, llm_configured: boolean, llm_model: string \| null}` |

---

## 12. Changelog

| Version | Date | Change | Approved by |
|---|---|---|---|
| 1.0 | 2026-11-14 | Initial contract. Additions over the product spec's suggested endpoints: `/stats/*`, `/executions/{id}/events` (GET), `/investigations` (list), `/replays*`, `/anomalies/{id}`, `/health`. Reason: the dashboard needs aggregates and lists that the suggested endpoints didn't cover, and replay needs a worker handshake. | Jayden, Adit |
| 1.1 | 2026-11-14 | §8: corrected the comment on `Anomaly.execution_id`. It said the field is null for agent-level anomalies, which contradicted the rule table in the same section (`repeated_timeouts`: `execution_id` = most recent one). It now says the field holds the most recent related execution for agent-level anomalies and is null only if none exists. Clarification only: the type is still `ID \| null`, and no field, endpoint or enum changed. | Jayden (made before Adit's kickoff; Adit to confirm) |
| 1.2 | 2026-11-15 | §10 sandbox rule clarified, because the v1.1 wording ("no tool executes for real") made outcome `fixed` impossible: a fixed agent runs past the point where the original failed and reaches calls that were never recorded. Now: recorded calls return their recording; an unrecorded call runs only if it is an LLM call or a tool declared `side_effects: false`; any other tool (including one that does not declare `side_effects`) is blocked with `SandboxRecordingMissing`. Additive: enum `ReplaySource`; every step of a replay execution carries `metadata.replay_source`; `StepDiff` gains `replay_source`. No field was removed or renamed. | Jayden (Adit to confirm) |
| 1.3 | 2026-12-25 | Multiplayer M1. §13 Share API on a separate gateway process; §14 run control (share links, interventions, SDK command poll); 5 `control.*` event types; `POST /executions` gains `controllable`; new error codes and ID prefixes. §8: baselines exclude intervened runs, `duration_spike.v2` uses active time, `stale_execution.v2` treats a paused run's command polls as signs of life (identical for non-controllable runs). No v1.2 field, endpoint or response changed. | Jayden, Adit |
| 1.4 | proposed 2026-12-25 | §8: `duration_spike.v3` leaves out the time before a controllable run's first step, in the run and in its baseline. People join in that time, and a slow start could raise a false alarm. Same results for agents without controllable runs. Multiplayer M2, §13 and §14: several people can join with a controller link and one of them has control, with `/share/control/request`, `/share/control/hand-off`, `/share/control/changes`, `/share/heartbeat` and the dashboard's `/control/changes` and `/presence`; `RunControl` gains `control_requests`; error code `not_in_control`. §9: facts about interventions, evidence kind `intervention`. Changed from v1.3: a second controller link and a second person on one are allowed, so `controller_link_exists` and `controller_link_claimed` are no longer returned, and `claimed_by` is the first of several. No field, enum value or endpoint was removed. | nobody yet |

---

## 13. Share API

The base is `/api/v1`, so `/share/join` is `/api/v1/share/join`. Every endpoint here is served only by the share gateway.

| Method | Path | Body / query | Response |
|---|---|---|---|
| POST | `/share/join` | header `Authorization: Bearer <link token>`; body `{display_name: string}` (1–40 chars, trimmed) | `200 ShareSession` and `Set-Cookie: gw_participant=…`. If the browser already holds a valid cookie for this link, it returns that participant (rejoin). Any number of people can join with the same link. Joining with a controller link also gives control of the run if nobody has it (§14). |
| GET 🎟️ | `/share/session` | — | `ShareSession` |
| GET 🎟️ | `/share/trace` | — | `Trace` (§6) of the link's execution |
| GET 🎟️ | `/share/events` | `after_seq?`, `limit`, `offset` | Page of the raw events of that execution, in the §6 events shape, sorted by `seq`. With `after_seq`, only later events are returned and counted in `total` |
| GET 🎟️ | `/share/control` | — | `RunControl` |
| POST 🎟️ | `/share/control/request` | — | `200 RunControl`. Takes control if nobody has it or whoever has it is away. Otherwise it asks for it. The response shows which: you are the `controller`, or you are in `control_requests`. If you already have control, nothing changes. Viewer → `403 forbidden`. Run terminal → `409 execution_already_terminal`. |
| POST 🎟️ | `/share/control/hand-off` | `{participant_id: ID}` | `200 RunControl`, with that person as the `controller`. Viewer → `403 forbidden`. Run terminal → `409 execution_already_terminal`. You don't have control → `409 not_in_control`. Nobody with that id joined this run → `404 not_found`. That person can't have control, because they are a viewer, their link has ended or their browser has joined another link → `409 conflict`. Handing it to yourself changes nothing. |
| GET 🎟️ | `/share/control/changes` | `limit`, `offset` | `Page<ControlChange>`, sorted by `ordinal` |
| POST 🎟️ | `/share/heartbeat` | — | `200 Presence`. Says that this person is here, and returns who else is. |
| GET 🎟️ | `/share/interventions` | `limit`, `offset` | `Page<Intervention>`, sorted by `ordinal` |
| POST 🎟️ | `/share/interventions` | `{action: InterventionAction, text?: string, client_request_id: string}` | `201 Intervention`; `200` with the original row if `client_request_id` was already used by this participant. Errors, in this order: viewer → `403 forbidden`; run not controllable → `409 run_not_controllable`; run terminal → `409 execution_already_terminal`; you don't have control → `409 not_in_control`; not allowed from the current state → `409 invalid_control_transition`. A repeated `client_request_id` gets its original row even if control has moved on since. `text` is required for `instruct` (1–2000 chars) and must be null otherwise. |
| GET 🎟️ | `/share/hint` | — | `StreamHint` (the polling fallback) |
| GET 🎟️ | `/share/stream` | — | `text/event-stream`, described below |

**Allowed transitions:**
- `pause`: from `running`.
- `resume`: from `pause_requested`, `paused` or `pause_expired`.
- `instruct`: from any state while the run is not terminal.

**Cookie.** `gw_participant` is an opaque secret, stored hashed.
- Attributes: `HttpOnly; SameSite=Strict; Path=/api/v1/share`. It is `Secure` when the forwarder says the page was loaded over HTTPS (`X-Forwarded-Proto: https`). The gateway itself only ever sees plain HTTP.
- `Max-Age` runs until the link expires.
- There is one per browser. Joining a second link replaces the first seat. If the first seat had control of its run, it gives it up at once. Trying both roles on one computer takes two browser profiles.
- A browser that rejoins keeps the name it first joined with.

**Requests.**
- Credentials are checked first, so a request without valid ones gets `401` whatever else is wrong with it.
- POST bodies must be `application/json` and at most 64 KB, otherwise `400 bad_request`.

**The forwarder** (frontend, `/api/v1/share/*` → the gateway):
- It passes `Authorization`, `Cookie` and `Set-Cookie` through.
- It sets `X-Forwarded-Proto` itself, to the scheme of `SHARE_PUBLIC_ORIGIN` (`https` or `http`), and never takes it over from the request. Behind a tunnel the forwarder only ever sees plain HTTP, so it can't find out by itself.
- `SHARE_PUBLIC_ORIGIN` is the origin people open, for example `https://demo.example`. The backend already uses it to build `join_url`, and the share-only frontend must be started with the same value. If it is empty, there is no public origin and the forwarder sends `http`.
- With an `https` origin, open the share page through that origin, also on the host's own computer: some browsers refuse a `Secure` cookie on `http://localhost`.
- It does not buffer or compress the stream, and it closes its request to the gateway when the browser leaves.

**Stream.**
- Headers: `Cache-Control: no-cache, no-transform` and `X-Accel-Buffering: no`.
- The server first sends `retry: 3000`, then `event: hello` with a `StreamHint`.
- After that it sends `event: changed` with a fresh `StreamHint` whenever any field of it has changed. Changes are coalesced, at most one frame per 250 ms.
- After 15 s without a frame it sends `event: ping`, also with the current `StreamHint`. It is a real event and not an SSE comment, because `EventSource` never shows comments to the page.
- When the execution is terminal, it sends `event: end` with the final hint and closes. A stream opened after that gets `hello` and then `end`.
- When the link is revoked or expires, it sends `event: revoked` with data `{}` and closes.
- Every frame but `revoked` carries the whole snapshot, so there is no `Last-Event-ID`.
- **Client rules:**
  - Handle every `StreamHint` the same way, whichever frame or poll it came in. If `last_seq` has moved, refetch the trace (and the events, if shown). If `control_revision` has moved, refetch `/share/control` and `/share/interventions`, and `/share/control/changes` if shown.
  - Send `POST /share/heartbeat` when the page opens, every 10 s while it is visible, and at once when it becomes visible again. It works the same whether the page streams or polls.
  - Call `close()` on `end` and on `revoked`. Otherwise `EventSource` reconnects every 3 s.
  - `EventSource` cannot see a `401`. If the stream does not open, ask `GET /share/session`.
  - If nothing arrives for 35 s, which is two missed pings, reconnect.
  - After 2 failed reconnects, poll `/share/hint` every 3 s, and retry the stream every 30 s.

**Known limit (M1).** A shared trace can mention the agent's other runs: an agent-level anomaly lists the ids and statuses of earlier ones, and rules that use a baseline quote its tool names and medians. It never contains their inputs, outputs or errors, and no share route accepts an id. The share page shows such ids as plain text and doesn't link to them. That is acceptable for demo data and has to go before anyone shares real runs.

---

## 14. Run control

```ts
interface ParticipantRef {
  id: ID;                          // ptc_
  display_name: string;
  name_verified: boolean;          // always false: names are typed by the user, never checked
  role: ShareRole;                 // the role of the link they joined with; who has control is RunControl.controller
}

interface ShareLink {
  id: ID;                          // shr_
  execution_id: ID;
  role: ShareRole;
  label: string | null;
  created_at: Timestamp;
  expires_at: Timestamp;           // default created_at + 24 h; at most 7 days
  revoked_at: Timestamp | null;
  claimed_by: ParticipantRef | null;   // controller links: the first person who joined with it; always null for viewer links
  participant_count: number;
}

interface ShareLinkCreated {
  link: ShareLink;
  token: string;                   // "gws_" + 43 base64url chars. Returned once, never stored in plain text
  join_path: string;               // "/live#t=<token>". The token is in the fragment, so it is never sent in a page request
  join_url: string | null;         // join_path on the backend's configured public origin; null if none is configured
}

interface ShareSession {
  participant: ParticipantRef;
  execution_id: ID;
  agent_name: string;
  link_expires_at: Timestamp;
}

interface Checkpoint {
  step_type: StepType;
  name: string;                    // the step, tool or LLM call that was about to start
}

interface RunControl {
  execution_id: ID;
  controllable: boolean;
  state: ControlState | null;      // null when controllable is false. After the run has ended: its last value
  paused_ms: number;               // sum of paused_ms over control.resumed and control.pause_expired events; 0 if never paused.
                                   // A hold still open when the run ends counts up to the terminal event
  paused_since: Timestamp | null;  // set while state is "paused"; null once the run has ended
  held_before: Checkpoint | null;  // what the agent is held before; set exactly while paused_since is
  sdk_last_poll_at: Timestamp | null;
  controller: ParticipantRef | null;   // who has control of the run; null if nobody has. See "Who has control"
  control_requests: ControlRequest[];  // who has asked for control and not got it yet, oldest request first
  last_intervention_ordinal: number;   // 0 if none
}

interface ControlRequest {
  participant: ParticipantRef;
  requested_at: Timestamp;
}

interface ControlChange {
  ordinal: number;                 // 1-based within the execution
  changed_at: Timestamp;
  reason: ControlChangeReason;
  controller: ParticipantRef;      // who got control
  previous_controller: ParticipantRef | null;   // who had it until then; null if nobody did
}

interface Presence {
  execution_id: ID;
  people: ParticipantRef[];        // everybody who is here, in the order they joined
  lease_remaining_ms: number | null;   // how long until others may take control from the controller; 0 if they already may; null if nobody has control or the run has ended
}

interface Intervention {
  id: ID;                          // ivn_
  execution_id: ID;
  ordinal: number;                 // 1-based within the execution
  action: InterventionAction;
  text: string | null;             // the instruction, for "instruct"
  actor: ParticipantRef;
  created_at: Timestamp;
  control_state_before: ControlState;
  control_state_after: ControlState;   // the requested state, e.g. "pause_requested"
  status: InterventionStatus;
  delivered_at: Timestamp | null;      // the SDK fetched it from /commands
  confirmed_at: Timestamp | null;      // the SDK's control.* event for it was ingested
  confirmed_by_seq: number | null;     // that event's seq in this execution's event log
  read_at: Timestamp | null;           // "instruct" only: control.instruction_read was ingested
  read_by_seq: number | null;
}

interface StreamHint {
  execution_id: ID;
  execution_status: ExecutionStatus;
  last_seq: number;                    // 0 if no events yet
  last_intervention_ordinal: number;
  control_revision: number;            // goes up whenever RunControl or an Intervention changes; see below
  control_state: ControlState | null;
}

interface Command {
  intervention_id: ID;
  ordinal: number;
  action: InterventionAction;
  text: string | null;
  created_at: Timestamp;
}

interface CommandBatch {
  execution_id: ID;
  control_state: ControlState;
  commands: Command[];                 // ordinal > after_ordinal, ascending
}
```

**Who has control.** A controller link gives the right to have control of the run. One person at a time has it: `RunControl.controller`. Only they can pause, resume, instruct and hand off. A run can have several controller links, and several people can join with each.
- **Getting it** adds a `ControlChange` row with one of these reasons:
  - `joined`: they joined, or rejoined, with a controller link while nobody had control.
  - `taken`: they asked for it while nobody had it, or while the controller was away.
  - `handed_off`: the controller gave it to them.
- **Here or away.** A person is here for 30 s after each sign of life, and away after that. Signs of life are joining, the heartbeat and every other POST. Somebody whose link has ended, or whose browser has joined another link, is gone at once.
- **Being away does not end control.** The controller keeps it, and can go on using it when they come back, until somebody else takes it. The 30 s are the lease: `lease_remaining_ms` counts them down.
- **Losing it without a successor.** `controller` becomes null when the controller's link is revoked or expires, or when their browser joins another link. Then the next person who asks gets it.
- **Asking.** A request ends when that person gets control, when their link ends, when their browser joins another link or when the run ends. It changes nothing by itself: the controller hands control over, or ignores it. There is no "decline". Asking again changes nothing while the controller is here.
- **When the controller goes away,** a request that is already there isn't granted by itself, and `control_revision` doesn't move. A page sees it in the answer to its heartbeat, as `lease_remaining_ms: 0`, and can offer to take control again. The first person who asks from then on gets it.
- **The run doesn't notice.** A change of control leaves the control state, and every intervention already sent, as they are. A new controller can resume what somebody else paused. The SDK is not told. It is not an intervention either, so by itself it doesn't take the run out of the baseline (§8).
- **What is recorded.** Every time somebody gets control. Asking for it and losing it without a successor leave no row; `previous_controller` is then null in the next one.
- **Names are not verified.** Control goes to a participant id. "Sam" is whoever typed that name.

**Presence** changes all the time, so it is not in `RunControl` or `StreamHint`, and it never moves `control_revision`. A page gets it in the answer to its own heartbeat. Everybody on a run can see the names of everybody else who is here. A page that sends no heartbeat, such as one written for v1.3, counts as away 30 s after its last POST.

**Pages written for v1.3** keep working while a run has one controller link and one person on it: `control_requests` is then always empty, and nobody can take control. With a second person on a controller link, such a page can lose control 30 s after its last POST, because it sends no heartbeat. It then gets `409 not_in_control`, which it doesn't know, and has no way to ask for control back. So don't add a second person until the page has v1.4.

**Intervention rows.** The identity, action, text, time and before/after states of a row never change. Only the delivery fields (`status`, `delivered_at`, `confirmed_*`, `read_*`) are filled in, each once.
- `status` goes `sent` → `delivered` → `confirmed`.
- It is `cancelled` for a pause that a later resume superseded before it took effect.
- It is `not_applied` if the run ended before the SDK confirmed it. `delivered_at` shows whether the SDK had fetched it.

**`control_revision`.** It goes up whenever anything in the run's `RunControl` or in one of its `Intervention` rows changes. That includes a command being delivered, confirmed, read, cancelled or not applied, and somebody getting, losing or asking for control. Being away is not a change.
- The only exception is `sdk_last_poll_at`. It changes about once a second while the agent runs, and it would wake every page each time. A page that shows it refetches `/share/control` on a timer; pings don't come while other frames do.
- It never goes down. Only compare it with the value you had: the size of a step means nothing, and it can go up when nothing you can see has changed.
- When the controller's or a requester's link expires, `RunControl` changes without a write: `controller` becomes null, or the request leaves `control_requests`. An open stream reports it with its next frame, at most 15 s later.
- It is 0 for runs that are not controllable.

**After the run has ended.** `state` keeps the last value it had, for good. A completed run can say `running`, or `paused` if it ended during a pause. It says nothing about the run any more, so decide by the execution's status first: `execution_status` in the hint, `status` in the trace. The control bar is then off, whatever `state` says. `paused_since` and `held_before` are null, `paused_ms` is final, and every request that wasn't confirmed is `not_applied`. `controller` stays whoever had control last, as long as their link is active, and `control_requests` is empty. The same goes for `control_state` in `StreamHint`.

The endpoints below are on the main API, which is local and never served by the gateway. Dashboard endpoints are unauthenticated, per §0.

| Method | Path | Body / query | Response |
|---|---|---|---|
| POST | `/executions/{execution_id}/share-links` | `{role: ShareRole, label?: string, expires_in_ms?: number}` | `201 ShareLinkCreated`. Errors: controller link for a non-controllable run → `409 run_not_controllable`; controller link for a terminal run → `409 execution_already_terminal`. Viewer links work on any run. A run can have any number of links of both roles. |
| GET | `/executions/{execution_id}/share-links` | `limit`, `offset` | `Page<ShareLink>`, default sort `-created_at` |
| DELETE | `/executions/{execution_id}/share-links/{link_id}` | — | `200 ShareLink` with `revoked_at` set (idempotent). That link's participants get `401` on their next request, and their streams receive `revoked`. If one of them had control, nobody has it now. |
| GET | `/executions/{execution_id}/control` | — | `RunControl` (`controllable: false` for ordinary runs) |
| GET | `/executions/{execution_id}/control/changes` | `limit`, `offset` | `Page<ControlChange>`, sorted by `ordinal`; empty for ordinary runs |
| GET | `/executions/{execution_id}/presence` | — | `Presence`. Looking at the dashboard doesn't make anybody present. |
| GET | `/executions/{execution_id}/interventions` | `limit`, `offset` | `Page<Intervention>`, sorted by `ordinal` |
| GET 🔑 | `/executions/{execution_id}/commands` | `after_ordinal` (default 0) | `CommandBatch`. Sets `delivered_at` on returned rows that don't have it yet. Not controllable → `409 run_not_controllable`. A run that has ended still answers, so the SDK does not mistake the end for an outage. |

**SDK behaviour.** This note is informative: the SDK is documented in `docs/API.md`. It is included because the UI shows its effects.
- A controllable run polls `/commands` about once a second.
- It applies commands at checkpoints: before a step, a tool call or an LLM call.
- `paused` and `pause_expired` both block tools with side effects. Tools that don't declare `side_effects` count as having them.
- A blocked tool shows in the trace as a failed tool step with error type `SideEffectBlocked`.
- A pause can hold the agent right before a tool it has already decided to call. After a resume that call runs first, and only then does the agent read an instruction sent during the pause. `RunControl.held_before` says what the agent is held before, so the control bar can warn: "Paused right before issue_refund. Resuming runs it."
