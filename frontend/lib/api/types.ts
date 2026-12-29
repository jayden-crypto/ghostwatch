/**
 * What the backend sends and accepts, written by hand after `backend/app/schemas/`.
 *
 * Keys are snake_case exactly as they cross the wire: nothing here is renamed or converted.
 * Every listed key is always present; "absent" is `null`, never a missing key.
 * If this file and the backend disagree, this file is wrong. Nothing checks that automatically.
 * Section numbers (§) here and in other comments refer to the old API contract (CONTRIBUTING.md, "Changing the API").
 */

// ── §1 Enums ────────────────────────────────────────────────────────────────

export const EXECUTION_STATUSES = ["running", "completed", "failed", "timed_out"] as const;
export type ExecutionStatus = (typeof EXECUTION_STATUSES)[number];

export const STEP_STATUSES = ["running", "completed", "failed"] as const;
export type StepStatus = (typeof STEP_STATUSES)[number];

export const STEP_TYPES = [
  "input",
  "llm_call",
  "tool_call",
  "retrieval",
  "reasoning",
  "output",
  "custom",
] as const;
export type StepType = (typeof STEP_TYPES)[number];

export const SEVERITIES = ["low", "medium", "high", "critical"] as const;
export type Severity = (typeof SEVERITIES)[number];

export const ANOMALY_TYPES = [
  "duration_spike",
  "token_spike",
  "repeated_tool_failure",
  "excessive_retries",
  "repeated_timeouts",
  "ghost_completion",
  "stale_execution",
  "unexpected_pattern",
  "repeated_step",
  "run_limit_exceeded",
] as const;
export type AnomalyType = (typeof ANOMALY_TYPES)[number];

export const ANOMALY_STATUSES = ["open", "acknowledged", "expected", "resolved"] as const;
export type AnomalyStatus = (typeof ANOMALY_STATUSES)[number];

export const AGENT_HEALTHS = ["healthy", "degraded", "failing", "idle"] as const;
export type AgentHealth = (typeof AGENT_HEALTHS)[number];

export const INVESTIGATION_STATUSES = ["queued", "running", "completed", "failed"] as const;
export type InvestigationStatus = (typeof INVESTIGATION_STATUSES)[number];

export const INVESTIGATION_TRIGGERS = ["manual", "auto_failure", "auto_anomaly"] as const;
export type InvestigationTrigger = (typeof INVESTIGATION_TRIGGERS)[number];

export const INVESTIGATION_PROVIDERS = ["fable", "rule_based"] as const;
export type InvestigationProvider = (typeof INVESTIGATION_PROVIDERS)[number];

export const CONFIDENCES = ["low", "medium", "high"] as const;
export type Confidence = (typeof CONFIDENCES)[number];

export const ROOT_CAUSE_STATUSES = ["confirmed", "probable", "insufficient_evidence", "no_problem_found"] as const;
export type RootCauseStatus = (typeof ROOT_CAUSE_STATUSES)[number];

export const EVIDENCE_KINDS = ["step", "event", "metric", "baseline", "execution", "anomaly", "intervention"] as const;
export type EvidenceKind = (typeof EVIDENCE_KINDS)[number];

export const REPLAY_MODES = ["sandbox", "live"] as const;
export type ReplayMode = (typeof REPLAY_MODES)[number];

export const REPLAY_STATUSES = ["pending", "claimed", "completed", "failed"] as const;
export type ReplayStatus = (typeof REPLAY_STATUSES)[number];

export const REPLAY_OUTCOMES = [
  "same_failure",
  "different_failure",
  "fixed",
  "regressed",
  "both_succeeded",
  "inconclusive",
] as const;
export type ReplayOutcome = (typeof REPLAY_OUTCOMES)[number];

export const STEP_CHANGES = ["unchanged", "status_changed", "output_changed", "added", "removed"] as const;
export type StepChange = (typeof STEP_CHANGES)[number];

/** §10: what really happened for a step of a replay execution. */
export const REPLAY_SOURCES = ["recorded", "executed", "blocked"] as const;
export type ReplaySource = (typeof REPLAY_SOURCES)[number];

export const EVENT_TYPES = [
  "step.started",
  "step.completed",
  "step.failed",
  "execution.completed",
  "execution.failed",
  "execution.timed_out",
  "log",
  "control.paused",
  "control.resumed",
  "control.pause_expired",
  "control.instruction_received",
  "control.instruction_read",
] as const;
export type EventType = (typeof EVENT_TYPES)[number];

export const LOG_LEVELS = ["debug", "info", "warning", "error"] as const;
export type LogLevel = (typeof LOG_LEVELS)[number];

/** §0 error table. */
export const ERROR_CODES = [
  "bad_request",
  "unauthorized",
  "not_found",
  "conflict",
  "execution_already_terminal",
  "validation_error",
  "side_effect_authorization_required",
  "internal_error",
  "llm_unavailable",
  "forbidden",
  "run_not_controllable",
  "invalid_control_transition",
  /** A controller link, but somebody else has control; details.controller is who has it, or null. */
  "not_in_control",
] as const;
export type ErrorCode = (typeof ERROR_CODES)[number];

export const SHARE_ROLES = ["viewer", "controller"] as const;
export type ShareRole = (typeof SHARE_ROLES)[number];
export const CONTROL_STATES = ["running", "pause_requested", "paused", "resume_requested", "pause_expired"] as const;
export type ControlState = (typeof CONTROL_STATES)[number];
export const INTERVENTION_ACTIONS = ["pause", "resume", "instruct"] as const;
export type InterventionAction = (typeof INTERVENTION_ACTIONS)[number];
export const INTERVENTION_STATUSES = ["sent", "delivered", "confirmed", "cancelled", "not_applied"] as const;
export type InterventionStatus = (typeof INTERVENTION_STATUSES)[number];
export const PAUSE_EXPIRY_REASONS = ["max_pause", "ghostwatch_unreachable"] as const;
export type PauseExpiryReason = (typeof PAUSE_EXPIRY_REASONS)[number];
export const STREAM_EVENT_NAMES = ["hello", "changed", "ping", "end", "revoked"] as const;
export type StreamEventName = (typeof STREAM_EVENT_NAMES)[number];
export const CONTROL_CHANGE_REASONS = ["joined", "taken", "handed_off", "released"] as const;
export type ControlChangeReason = (typeof CONTROL_CHANGE_REASONS)[number];

export const STATS_WINDOWS = ["24h", "7d", "30d"] as const;
export type StatsWindow = (typeof STATS_WINDOWS)[number];

export const STATS_BUCKETS = ["hour", "day"] as const;
export type StatsBucket = (typeof STATS_BUCKETS)[number];

// ── §2 Shared types ─────────────────────────────────────────────────────────

/** Prefixed opaque id (`exe_` + 32 lowercase hex). Never parsed. */
export type ID = string;
/** ISO 8601, UTC, millisecond precision, `Z` suffix. */
export type Timestamp = string;
export type Json = null | boolean | number | string | Json[] | { [k: string]: Json };

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface ErrorInfo {
  type: string;
  message: string;
  stacktrace: string | null;
}

export interface Evidence {
  kind: EvidenceKind;
  label: string;
  ref_id: ID | null;
  field: string | null;
  observed: Json;
  expected: Json;
  excerpt: string | null;
}

/** §0: what a payload field larger than 64 KB is stored as. */
export interface TruncatedPayload {
  _truncated: true;
  original_bytes: number;
  preview: string;
}

/** §0: body of every non-2xx response. */
export interface ErrorEnvelope {
  error: {
    code: ErrorCode;
    message: string;
    details: Json;
  };
}

// ── §3 Agents ───────────────────────────────────────────────────────────────

export interface AgentStats {
  total_executions: number;
  completed: number;
  failed: number;
  timed_out: number;
  running: number;
  success_rate: number | null;
  avg_duration_ms: number | null;
  open_anomalies: number;
  last_execution: ExecutionSummary | null;
  health: AgentHealth;
}

export interface Agent {
  id: ID;
  name: string;
  slug: string;
  description: string | null;
  framework: string | null;
  metadata: { [k: string]: Json };
  created_at: Timestamp;
  stats: AgentStats;
}

/** The calls of one tool in some of the agent's runs, and what the limit would have done to them. */
export interface BacktestGroup {
  runs: number;
  calls: number;
  blocked: number;
  not_checked: number;
  runs_blocked: number;
  highest: number | null;
}

/** GET /agents/{agent_id}/backtest: what `gw.max_value(field, max_value)` would have done to the stored runs. */
export interface LimitBacktest {
  tool_name: string;
  field: string;
  max_value: number;
  good: BacktestGroup;
  other: BacktestGroup;
  /** Runs with a blocked call, at most 50, good ones first. `good.runs_blocked + other.runs_blocked` is the total. */
  runs: { execution_id: ID; started_at: Timestamp; good: boolean; blocked: number; highest: number | null }[];
}

/** GET /executions/{execution_id}/limit-suggestions. `reason` says why there is none. */
export interface LimitSuggestions {
  /** `code` goes into `@gw.tool(limits=[...])`. `observed` is null for a number that JavaScript can't hold. */
  suggestions: { step_id: ID; observed: number | null; code: string; backtest: LimitBacktest }[];
  reason: "no_numbers" | "too_few_good_runs" | "nothing_unusual" | null;
}

// ── §4 Executions ───────────────────────────────────────────────────────────

export interface ExecutionSummary {
  id: ID;
  agent_id: ID;
  agent_name: string;
  status: ExecutionStatus;
  started_at: Timestamp;
  ended_at: Timestamp | null;
  duration_ms: number | null;
  step_count: number;
  tokens_total: number | null;
  cost_usd: number | null;
  anomaly_count: number;
  has_investigation: boolean;
  replay_of: ID | null;
  error: ErrorInfo | null;
}

export interface ExecutionConfig {
  model: string | null;
  params: { [k: string]: Json };
  expected_steps: string[] | null;
  timeout_ms: number | null;
  /** Free-form extras are allowed. `limits` is only there if the run declared some: `max_steps`, `max_tokens`, `max_duration_ms`. */
  [k: string]: Json;
}

export interface ExecutionDetail extends ExecutionSummary {
  input: Json;
  output: Json;
  config: ExecutionConfig;
  tokens_input: number | null;
  tokens_output: number | null;
  tags: string[];
  replay_ids: ID[];
}

// ── §5 Events ───────────────────────────────────────────────────────────────

/** Response of POST /executions/{id}/events. The dashboard never calls it; typed for the fixtures. */
export interface IngestResponse {
  accepted: number;
  duplicates: number;
  execution_status: ExecutionStatus;
}

/**
 * One row of GET /executions/{id}/events (§6). The contract leaves this type unnamed; the name
 * matches the backend's schema. `payload` depends on `type` (§5) and is shown as recorded.
 */
export interface StoredEvent {
  id: ID;
  seq: number;
  type: EventType;
  timestamp: Timestamp;
  received_at: Timestamp;
  payload: { [k: string]: Json };
}

// ── §6 Traces ───────────────────────────────────────────────────────────────

export interface Step {
  id: ID;
  execution_id: ID;
  parent_step_id: ID | null;
  ordinal: number;
  depth: number;
  name: string;
  type: StepType;
  status: StepStatus;
  started_at: Timestamp;
  ended_at: Timestamp | null;
  duration_ms: number | null;
  offset_ms: number;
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

export interface Trace {
  execution: ExecutionDetail;
  steps: Step[];
  anomalies: Anomaly[];
  event_count: number;
}

// ── §7 Stats ────────────────────────────────────────────────────────────────

export interface StatsOverview {
  window: StatsWindow;
  total_agents: number;
  total_executions: number;
  completed: number;
  failed: number;
  timed_out: number;
  running: number;
  success_rate: number | null;
  avg_duration_ms: number | null;
  open_anomalies: number;
}

export interface TimeseriesPoint {
  bucket_start: Timestamp;
  completed: number;
  failed: number;
  timed_out: number;
  avg_duration_ms: number | null;
}

export interface StatsTimeseries {
  window: StatsWindow;
  bucket: StatsBucket;
  points: TimeseriesPoint[];
}

// ── §8 Anomalies ────────────────────────────────────────────────────────────

export interface Anomaly {
  id: ID;
  type: AnomalyType;
  severity: Severity;
  status: AnomalyStatus;
  agent_id: ID;
  agent_name: string;
  /** For agent-level anomalies: the most recent related execution. Null only if none exists. */
  execution_id: ID | null;
  detected_at: Timestamp;
  rule_id: string;
  title: string;
  explanation: string;
  evidence: Evidence[];
}

// ── §9 Investigations ───────────────────────────────────────────────────────

export interface Fact {
  id: string;
  statement: string;
  evidence: Evidence[];
}

export interface Hypothesis {
  id: string;
  statement: string;
  confidence: Confidence;
  reasoning: string;
  supporting_fact_ids: string[];
  contradicting_fact_ids: string[];
}

export interface Recommendation {
  id: string;
  action: string;
  rationale: string;
  hypothesis_id: string | null;
}

export interface RootCause {
  status: RootCauseStatus;
  statement: string;
  hypothesis_id: string | null;
  signature: string | null;
}

export interface InvestigationReport {
  summary: string;
  failing_step_id: ID | null;
  root_cause: RootCause;
  facts: Fact[];
  hypotheses: Hypothesis[];
  recommendations: Recommendation[];
  evidence_gaps: string[];
  relevant_step_ids: ID[];
}

export interface Investigation {
  id: ID;
  execution_id: ID;
  status: InvestigationStatus;
  trigger: InvestigationTrigger;
  provider: InvestigationProvider;
  model: string | null;
  created_at: Timestamp;
  completed_at: Timestamp | null;
  error: ErrorInfo | null;
  report: InvestigationReport | null;
}

// ── §10 Replays ─────────────────────────────────────────────────────────────

export interface RecordedCall {
  step_name: string;
  step_type: StepType;
  tool_name: string | null;
  occurrence: number;
  input: Json;
  output: Json;
  error: ErrorInfo | null;
}

export interface ReplayBundle {
  original_execution: ExecutionDetail;
  recorded_calls: RecordedCall[];
}

export interface StepDiff {
  ordinal: number;
  name: string;
  original_step_id: ID | null;
  replay_step_id: ID | null;
  change: StepChange;
  original_status: StepStatus | null;
  replay_status: StepStatus | null;
  /** `metadata.replay_source` of the replay step; null when there is no replay step. */
  replay_source: ReplaySource | null;
}

export interface ReplayComparison {
  original: ExecutionSummary;
  replay: ExecutionSummary;
  outcome: ReplayOutcome;
  duration_delta_ms: number | null;
  tokens_delta: number | null;
  step_count_delta: number;
  step_diffs: StepDiff[];
}

export interface Replay {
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
  comparison: ReplayComparison | null;
}

/** Response of POST /replays/{id}/claim. Used by the SDK worker only; typed for the fixtures. */
export interface ReplayClaim {
  replay: Replay;
  bundle: ReplayBundle;
}

// ── §11 Health ──────────────────────────────────────────────────────────────

export interface Health {
  status: "ok";
  version: string;
  database: "ok" | "error";
  llm_provider: InvestigationProvider;
  llm_configured: boolean;
  llm_model: string | null;
}

// ── §13 Share API and §14 Run control ───────────────────────────────────────

export interface ParticipantRef {
  id: ID; // ptc_
  display_name: string;
  /** Always false: names are typed by the user, never checked. */
  name_verified: boolean;
  /** The role of the link they joined with. Who has control is RunControl.controller. */
  role: ShareRole;
}

export interface ShareLink {
  id: ID; // shr_
  execution_id: ID;
  role: ShareRole;
  label: string | null;
  created_at: Timestamp;
  expires_at: Timestamp;
  revoked_at: Timestamp | null;
  /** Controller links: the first person who joined with it. Always null for viewer links. */
  claimed_by: ParticipantRef | null;
  participant_count: number;
}

/** POST /executions/{execution_id}/share-links. The token is returned once. */
export interface ShareLinkCreated {
  link: ShareLink;
  token: string;
  /** "/live#t=<token>": the token is in the fragment, so it is never sent in a page request. */
  join_path: string;
  /** join_path on the backend's configured public origin; null if none is configured. */
  join_url: string | null;
}

export interface ShareSession {
  participant: ParticipantRef;
  execution_id: ID;
  agent_name: string;
  link_expires_at: Timestamp;
}

export interface Checkpoint {
  step_type: StepType;
  /** The step, tool or LLM call that was about to start. */
  name: string;
}

export interface RunControl {
  execution_id: ID;
  controllable: boolean;
  /** Null when controllable is false. After the run has ended: its last value. */
  state: ControlState | null;
  paused_ms: number;
  /** Set while state is "paused"; null once the run has ended. */
  paused_since: Timestamp | null;
  /** What the agent is held before; set exactly while paused_since is. */
  held_before: Checkpoint | null;
  /** Not counted in control_revision: refetch /share/control on a timer to show it. */
  sdk_last_poll_at: Timestamp | null;
  /** Who has control of the run; null if nobody has (contract §14, "Who has control"). */
  controller: ParticipantRef | null;
  /** Who has asked for control and not got it yet, oldest request first. */
  control_requests: ControlRequest[];
  last_intervention_ordinal: number;
}

export interface ControlRequest {
  participant: ParticipantRef;
  requested_at: Timestamp;
}

/** One row for every time somebody got control or gave it up. */
export interface ControlChange {
  /** 1-based within the execution. */
  ordinal: number;
  changed_at: Timestamp;
  reason: ControlChangeReason;
  /** Who got control; null when somebody gave it up ("released"), so that nobody has it. */
  controller: ParticipantRef | null;
  /** Who had it until then; null if nobody did. */
  previous_controller: ParticipantRef | null;
}

/** POST /share/heartbeat and GET /executions/{execution_id}/presence. Never part of control_revision. */
export interface Presence {
  execution_id: ID;
  /** Everybody who is here, in the order they joined. */
  people: ParticipantRef[];
  /** Until others may take control from the controller; 0 if they already may; null if nobody has control or the run has ended. */
  lease_remaining_ms: number | null;
}

export interface Intervention {
  id: ID; // ivn_
  execution_id: ID;
  /** 1-based within the execution. */
  ordinal: number;
  action: InterventionAction;
  /** The instruction, for "instruct". */
  text: string | null;
  actor: ParticipantRef;
  created_at: Timestamp;
  control_state_before: ControlState;
  /** The requested state, e.g. "pause_requested". */
  control_state_after: ControlState;
  status: InterventionStatus;
  /** The SDK fetched it from /commands. */
  delivered_at: Timestamp | null;
  /** The SDK's control.* event for it was ingested. */
  confirmed_at: Timestamp | null;
  /** That event's seq in this execution's event log. */
  confirmed_by_seq: number | null;
  /** "instruct" only: control.instruction_read was ingested. */
  read_at: Timestamp | null;
  read_by_seq: number | null;
}

/** Every stream frame and GET /share/hint. Refetch the trace when last_seq moves; control, interventions and control changes when control_revision moves. */
export interface StreamHint {
  execution_id: ID;
  execution_status: ExecutionStatus;
  last_seq: number;
  last_intervention_ordinal: number;
  control_revision: number;
  control_state: ControlState | null;
}

export interface Command {
  intervention_id: ID;
  ordinal: number;
  action: InterventionAction;
  text: string | null;
  created_at: Timestamp;
}

/** GET /executions/{execution_id}/commands, the SDK's poll. */
export interface CommandBatch {
  execution_id: ID;
  control_state: ControlState;
  commands: Command[];
}

/** One message of /share/stream: the SSE event name and its data. Every one but `revoked` carries the whole hint. */
export type StreamMessage =
  | { event: Exclude<StreamEventName, "revoked">; data: StreamHint }
  | { event: "revoked"; data: Record<string, never> };

/** One frame of a recorded stream in the share.stream.* fixtures: `after_ms` since the stream opened. */
export type StreamFrame = StreamMessage & { after_ms: number };

// ── Request bodies and query params the dashboard sends ─────────────────────

/** GET /agents (§3). */
export interface AgentListParams {
  q?: string;
  health?: AgentHealth[];
  sort?: string;
  limit?: number;
  offset?: number;
}

export const EXECUTION_SORT_FIELDS = ["started_at", "duration_ms", "tokens_total", "cost_usd"] as const;
export type ExecutionSortField = (typeof EXECUTION_SORT_FIELDS)[number];
export type ExecutionSort = ExecutionSortField | `-${ExecutionSortField}`;

/** GET /executions (§4). */
export interface ExecutionListParams {
  agent_id?: ID;
  status?: ExecutionStatus[];
  started_after?: Timestamp;
  started_before?: Timestamp;
  min_duration_ms?: number;
  max_duration_ms?: number;
  has_anomaly?: boolean;
  is_replay?: boolean;
  replay_of?: ID;
  q?: string;
  sort?: ExecutionSort;
  limit?: number;
  offset?: number;
}

/** GET /executions/{id}/events (§6). */
export interface EventListParams {
  limit?: number;
  offset?: number;
}

/** GET /stats/timeseries (§7). */
export interface TimeseriesParams {
  window?: StatsWindow;
  bucket?: StatsBucket;
  agent_id?: ID;
}

/** GET /anomalies (§8). */
export interface AnomalyListParams {
  agent_id?: ID;
  execution_id?: ID;
  type?: AnomalyType;
  severity?: Severity[];
  status?: AnomalyStatus[];
  limit?: number;
  offset?: number;
}

/** GET /investigations (§9). */
export interface InvestigationListParams {
  status?: InvestigationStatus;
  agent_id?: ID;
  limit?: number;
  offset?: number;
}

/** POST /investigations/{execution_id} (§9). */
export interface InvestigationCreateBody {
  force?: boolean;
}

/** GET /replays (§10). */
export interface ReplayListParams {
  original_execution_id?: ID;
  status?: ReplayStatus;
  limit?: number;
  offset?: number;
}

/** POST /executions/{execution_id}/replay (§10). */
export interface ReplayCreateBody {
  mode: ReplayMode;
  authorize_side_effects?: boolean;
  note?: string;
}

/** PATCH /anomalies/{anomaly_id} (§8, P1). */
export interface AnomalyUpdateBody {
  status: AnomalyStatus;
}

export interface PageParams {
  limit?: number;
  offset?: number;
}

/** POST /executions/{execution_id}/share-links. `expires_in_ms` defaults to 24 h, at most 7 days. */
export interface ShareLinkCreateBody {
  role: ShareRole;
  label?: string;
  expires_in_ms?: number;
}

/** POST /share/join. 1–40 characters once trimmed. */
export interface ShareJoinBody {
  display_name: string;
}

export interface ShareEventListParams extends PageParams {
  /** Only events after this seq, counted in `total` too. */
  after_seq?: number;
}

/** POST /share/interventions. `text` is required for "instruct" (1–2000 characters) and null otherwise. */
export interface InterventionCreateBody {
  action: InterventionAction;
  text?: string | null;
  /** Repeating one returns the original row, so a lost response can be retried safely. */
  client_request_id: string;
}
