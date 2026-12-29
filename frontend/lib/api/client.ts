/**
 * The one door to data. Every request in the app goes through `api`.
 *
 * This is the only module that knows whether the data is live or mocked. It picks an adapter from
 * NEXT_PUBLIC_API_MODE and loads it on first use, so a live build never downloads the fixtures.
 */
import { API_MODE } from "./config";
import type {
  Agent,
  AgentListParams,
  Anomaly,
  ControlChange,
  AnomalyListParams,
  AnomalyUpdateBody,
  EventListParams,
  ExecutionDetail,
  ExecutionListParams,
  ExecutionSummary,
  Health,
  ID,
  Intervention,
  Investigation,
  LimitSuggestions,
  InvestigationCreateBody,
  InvestigationListParams,
  Page,
  PageParams,
  Presence,
  Replay,
  ReplayCreateBody,
  ReplayListParams,
  RunControl,
  ShareLink,
  ShareLinkCreateBody,
  ShareLinkCreated,
  StatsOverview,
  StatsTimeseries,
  StatsWindow,
  StoredEvent,
  TimeseriesParams,
  Trace,
} from "./types";

/** One method per contract endpoint the dashboard calls. Both adapters implement exactly this. */
export interface GhostwatchApi {
  /** GET /health */
  health(): Promise<Health>;
  /** GET /agents */
  listAgents(params?: AgentListParams): Promise<Page<Agent>>;
  /** GET /agents/{agent_id} */
  getAgent(agentId: ID): Promise<Agent>;
  /** GET /executions */
  listExecutions(params?: ExecutionListParams): Promise<Page<ExecutionSummary>>;
  /** GET /executions/{execution_id} */
  getExecution(executionId: ID): Promise<ExecutionDetail>;
  /** GET /executions/{execution_id}/trace */
  getTrace(executionId: ID): Promise<Trace>;
  /** GET /executions/{execution_id}/events */
  listEvents(executionId: ID, params?: EventListParams): Promise<Page<StoredEvent>>;
  /** GET /stats/overview */
  statsOverview(window?: StatsWindow): Promise<StatsOverview>;
  /** GET /stats/timeseries */
  statsTimeseries(params?: TimeseriesParams): Promise<StatsTimeseries>;
  /** GET /anomalies */
  listAnomalies(params?: AnomalyListParams): Promise<Page<Anomaly>>;
  /** GET /anomalies/{anomaly_id} */
  getAnomaly(anomalyId: ID): Promise<Anomaly>;
  /** PATCH /anomalies/{anomaly_id} */
  updateAnomaly(anomalyId: ID, body: AnomalyUpdateBody): Promise<Anomaly>;
  /** GET /executions/{execution_id}/limit-suggestions */
  getLimitSuggestions(executionId: ID): Promise<LimitSuggestions>;
  /** GET /investigations */
  listInvestigations(params?: InvestigationListParams): Promise<Page<Investigation>>;
  /** GET /investigations/{execution_id}. Rejects with `not_found` when none exists yet. */
  getInvestigation(executionId: ID): Promise<Investigation>;
  /** POST /investigations/{execution_id} */
  createInvestigation(executionId: ID, body?: InvestigationCreateBody): Promise<Investigation>;
  /** GET /replays */
  listReplays(params?: ReplayListParams): Promise<Page<Replay>>;
  /** GET /replays/{replay_id} */
  getReplay(replayId: ID): Promise<Replay>;
  /** POST /executions/{execution_id}/replay */
  createReplay(executionId: ID, body: ReplayCreateBody): Promise<Replay>;
  /** POST /executions/{execution_id}/share-links. The token is in the response only. */
  createShareLink(executionId: ID, body: ShareLinkCreateBody): Promise<ShareLinkCreated>;
  /** GET /executions/{execution_id}/share-links */
  listShareLinks(executionId: ID, params?: PageParams): Promise<Page<ShareLink>>;
  /** DELETE /executions/{execution_id}/share-links/{link_id}. Idempotent. */
  revokeShareLink(executionId: ID, linkId: ID): Promise<ShareLink>;
  /** GET /executions/{execution_id}/control */
  getControl(executionId: ID): Promise<RunControl>;
  /** GET /executions/{execution_id}/control/changes */
  listControlChanges(executionId: ID, params?: PageParams): Promise<Page<ControlChange>>;
  /** GET /executions/{execution_id}/interventions */
  listInterventions(executionId: ID, params?: PageParams): Promise<Page<Intervention>>;
  /** GET /executions/{execution_id}/presence */
  getPresence(executionId: ID): Promise<Presence>;
}

let adapter: Promise<GhostwatchApi> | undefined;

function loadAdapter(): Promise<GhostwatchApi> {
  adapter ??=
    API_MODE === "live"
      ? import("./live").then((module) => module.liveApi)
      : import("./mock").then((module) => module.mockApi);
  return adapter;
}

type Method = keyof GhostwatchApi;

export const api = new Proxy({} as GhostwatchApi, {
  get:
    (_target, method: Method) =>
    async (...args: unknown[]) => {
      const implementation = (await loadAdapter())[method] as (...args: unknown[]) => Promise<unknown>;
      return implementation(...args);
    },
});
