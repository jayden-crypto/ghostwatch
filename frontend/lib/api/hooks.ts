"use client";

/**
 * TanStack Query hooks, one per endpoint. Components use these and never call `api` directly, so
 * cache keys and polling rules live in one place.
 *
 * Polling (kickoff decisions): a trace refetches every 3 s while its execution is running, and every 5 s for
 * up to an hour after Ghostwatch timed it out, until the agent reports its own end; an
 * investigation every 2 s while queued or running; a replay every 2 s until completed or failed.
 * Polling stops by itself when the status is terminal.
 */
import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef } from "react";

import { hear, type Heard } from "@/lib/live/agent-silence";
import { awaitsLateEvents, isTimeoutAt, lateEventsOf, type LateEvents } from "@/lib/trace/late";
import { useNow } from "@/lib/use-now";

import { api } from "./client";
import { ApiError, isNotFound } from "./errors";
import type {
  AgentListParams,
  AnomalyListParams,
  AnomalyStatus,
  EventListParams,
  ExecutionListParams,
  ID,
  Investigation,
  InvestigationCreateBody,
  InvestigationListParams,
  PageParams,
  Replay,
  ReplayCreateBody,
  ReplayListParams,
  RunControl,
  StatsWindow,
  StoredEvent,
  TimeseriesParams,
  Trace,
} from "./types";

/** Lists that show what agents are doing right now refresh at this interval. */
export const LIST_POLL_MS = 5_000;
export const TRACE_POLL_MS = 3_000;
export const INVESTIGATION_POLL_MS = 2_000;
export const REPLAY_POLL_MS = 2_000;

export const keys = {
  health: ["health"] as const,
  agents: (params: AgentListParams = {}) => ["agents", "list", params] as const,
  agent: (id: ID) => ["agents", "detail", id] as const,
  executions: (params: ExecutionListParams = {}) => ["executions", "list", params] as const,
  execution: (id: ID) => ["executions", "detail", id] as const,
  trace: (id: ID) => ["executions", "trace", id] as const,
  events: (id: ID, params: EventListParams = {}) => ["executions", "events", id, params] as const,
  lateEvents: (id: ID, eventCount: number) => ["executions", "late-events", id, eventCount] as const,
  control: (id: ID) => ["executions", "control", id] as const,
  interventions: (id: ID, params: PageParams = {}) => ["executions", "interventions", id, params] as const,
  presence: (id: ID) => ["executions", "presence", id] as const,
  controlChanges: (id: ID) => ["executions", "control-changes", id] as const,
  statsOverview: (window: StatsWindow) => ["stats", "overview", window] as const,
  statsTimeseries: (params: TimeseriesParams = {}) => ["stats", "timeseries", params] as const,
  anomalies: (params: AnomalyListParams = {}) => ["anomalies", "list", params] as const,
  anomaly: (id: ID) => ["anomalies", "detail", id] as const,
  investigations: (params: InvestigationListParams = {}) => ["investigations", "list", params] as const,
  investigation: (executionId: ID) => ["investigations", "detail", executionId] as const,
  replays: (params: ReplayListParams = {}) => ["replays", "list", params] as const,
  replay: (id: ID) => ["replays", "detail", id] as const,
};

export const isInvestigationActive = (investigation: Investigation | null | undefined): boolean =>
  investigation?.status === "queued" || investigation?.status === "running";

/** `refetchInterval` keeps a view current while agents run; pass LIST_POLL_MS. */
interface Live {
  refetchInterval?: number;
}

/**
 * A view's polling, paused while its last answer was a 4xx: the same request would fail the same way (a bad
 * filter in the URL, an unknown id), and Retry or a new filter asks again. A network error or a 5xx keeps
 * polling, so a page recovers by itself when the backend comes back.
 */
export function pollEvery(interval: number | undefined) {
  if (interval === undefined) return undefined;
  return (query: { state: { error: unknown } }): number | false => {
    const { error } = query.state;
    const status = error instanceof ApiError ? error.status : null;
    return status !== null && status >= 400 && status < 500 ? false : interval;
  };
}

const poll = (live: Live) => ({ refetchInterval: pollEvery(live.refetchInterval) });

export const useHealth = (live: Live = {}) => useQuery({ queryKey: keys.health, queryFn: () => api.health(), ...poll(live) });

export const useAgents = (params: AgentListParams = {}, live: Live = {}) =>
  useQuery({ queryKey: keys.agents(params), queryFn: () => api.listAgents(params), placeholderData: keepPreviousData, ...poll(live) });

export const useAgent = (id: ID) => useQuery({ queryKey: keys.agent(id), queryFn: () => api.getAgent(id) });

/** `placeholderData` keeps the previous page on screen while a filter or page change loads. */
export const useExecutions = (params: ExecutionListParams = {}, options: { enabled?: boolean; refetchInterval?: number } = {}) =>
  useQuery({
    queryKey: keys.executions(params),
    queryFn: () => api.listExecutions(params),
    placeholderData: keepPreviousData,
    enabled: options.enabled,
    refetchInterval: pollEvery(options.refetchInterval),
  });

/**
 * The runs that are still going, for cards that only know a run's id. One request, however many cards ask.
 * Undefined while that isn't known. With more than 200 running, some are missing here, and the API still refuses.
 */
export function useRunningExecutionIds(enabled: boolean): ReadonlySet<ID> | undefined {
  const { data } = useExecutions({ status: ["running"], limit: 200 }, { enabled, refetchInterval: LIST_POLL_MS });
  return useMemo(() => data && new Set(data.items.map((execution) => execution.id)), [data]);
}

export const useExecution = (id: ID) => useQuery({ queryKey: keys.execution(id), queryFn: () => api.getExecution(id) });

export function useTrace(executionId: ID) {
  const client = useQueryClient();
  return useQuery({
    queryKey: keys.trace(executionId),
    queryFn: () => api.getTrace(executionId),
    refetchInterval: (query) => {
      const trace = query.state.data;
      if (!trace) return false;
      if (trace.execution.status === "running") return TRACE_POLL_MS;
      // Every page that uses this reads the log too (useLateEvents), but this isn't asked again when that is done.
      const log = client.getQueryState<LateEvents | null>(keys.lateEvents(executionId, trace.event_count));
      return awaitsLateEvents(trace.execution, log?.data, Date.now(), log?.status === "error") ? LIST_POLL_MS : false;
    },
  });
}

/** The API's maximum page size for events. */
const EVENTS_PAGE = 200;

/**
 * Reads the log from its end back to the timeout: there is no filter to ask for that event directly. When the agent
 * reported the timeout itself, nothing before it matters either, so a long log isn't read to its start.
 */
async function readLateEvents(executionId: ID, eventCount: number, endedAt: string | null): Promise<LateEvents | null> {
  let events: StoredEvent[] = [];
  let end = eventCount;
  while (end > 0) {
    const offset = Math.max(0, end - EVENTS_PAGE);
    const page = await api.listEvents(executionId, { limit: end - offset, offset });
    events = [...page.items, ...events];
    if (page.items.some((event) => isTimeoutAt(event, endedAt))) break;
    end = offset;
  }
  return lateEventsOf(events);
}

/**
 * What arrived after Ghostwatch timed a run out. Read again whenever the trace counts more events, and then the
 * investigation and the raw events are fetched again too: the agent's own end starts a second investigation.
 */
export function useLateEvents(executionId: ID, trace: Trace | undefined) {
  const client = useQueryClient();
  const now = useNow();
  const status = trace?.execution.status;
  const eventCount = trace?.event_count ?? 0;
  const endedAt = trace?.execution.ended_at ?? null;

  // A change of this, not its first value, means that the run ended or that something arrived after its end.
  const revision = status === undefined ? null : status === "running" ? "running" : `${status} ${eventCount}`;
  const seen = useRef({ executionId, revision });
  useEffect(() => {
    const before = seen.current;
    seen.current = { executionId, revision };
    if (before.executionId !== executionId || before.revision === null || revision === null || before.revision === revision) return;
    void client.invalidateQueries({ queryKey: keys.investigation(executionId) });
    void client.invalidateQueries({ queryKey: ["executions", "events", executionId] });
  }, [client, executionId, revision]);

  const query = useQuery({
    queryKey: keys.lateEvents(executionId, eventCount),
    queryFn: () => readLateEvents(executionId, eventCount, endedAt),
    enabled: status === "timed_out",
    // What was known of this run stays until the new page is read; never another run's.
    placeholderData: (previous, previousQuery) => (previousQuery?.queryKey[2] === executionId ? previous : undefined),
  });
  return {
    late: query.data,
    error: query.error,
    loading: query.isLoading,
    refetch: query.refetch,
    watching: trace !== undefined && now !== null && awaitsLateEvents(trace.execution, query.data, now),
  };
}

/** `staleTime: 0` when following a link to one event, which may have been written since the page was cached. */
export const useEvents = (executionId: ID, params: EventListParams = {}, options: { enabled?: boolean; staleTime?: number } = {}) =>
  useQuery({
    queryKey: keys.events(executionId, params),
    queryFn: () => api.listEvents(executionId, params),
    placeholderData: keepPreviousData,
    enabled: options.enabled,
    // Only when set: an undefined staleTime would replace the default one (5 s) with 0.
    ...(options.staleTime === undefined ? {} : { staleTime: options.staleTime }),
  });

/**
 * Polled like the trace while the run is running, so the control tab follows it. The key changes when the
 * run ends, so it is fetched once more then: whatever happened since the last poll would be missed otherwise.
 */
export const useControl = (executionId: ID, running: boolean) =>
  useQuery({
    queryKey: [...keys.control(executionId), running ? "live" : "final"],
    queryFn: () => api.getControl(executionId),
    placeholderData: keepPreviousData,
    refetchInterval: running ? TRACE_POLL_MS : false,
  });

export interface WatchedControl {
  control: RunControl;
  /** Since when the agent has not asked for requests, as far as this page has seen. */
  heard: Heard;
}

/** The control of several runs that are going, by run id. A run whose answer hasn't come, or failed, is left out. */
export function useRunningControls(ids: readonly ID[]): ReadonlyMap<ID, WatchedControl> {
  const queryClient = useQueryClient();
  return useQueries({
    queries: ids.map((id) => {
      const queryKey = [...keys.control(id), "watched"];
      return {
        queryKey,
        queryFn: async (): Promise<WatchedControl> => {
          const sentAt = performance.now();
          const control = await api.getControl(id);
          const before = queryClient.getQueryData<WatchedControl>(queryKey)?.heard ?? null;
          return { control, heard: hear(before, control, sentAt, performance.now()) };
        },
        refetchInterval: LIST_POLL_MS,
      };
    }),
    combine: controlsById,
  });
}

const controlsById = (results: { data?: WatchedControl; isError: boolean }[]): ReadonlyMap<ID, WatchedControl> =>
  new Map(results.flatMap(({ data, isError }) => (data && !isError ? [[data.control.execution_id, data] as const] : [])));

export const useInterventions = (executionId: ID, params: PageParams, options: { enabled: boolean; running: boolean }) =>
  useQuery({
    // Fetched once more when the run ends, like useControl.
    queryKey: [...keys.interventions(executionId, params), options.running ? "live" : "final"],
    queryFn: () => api.listInterventions(executionId, params),
    placeholderData: keepPreviousData,
    enabled: options.enabled,
    refetchInterval: options.running ? TRACE_POLL_MS : false,
  });

/** Who got control of a shared run and who gave it up, polled and fetched once more at the end like useInterventions. */
export const useControlChanges = (executionId: ID, options: { enabled: boolean; running: boolean }) =>
  useQuery({
    queryKey: [...keys.controlChanges(executionId), options.running ? "live" : "final"],
    queryFn: () => api.listControlChanges(executionId, { limit: 200 }),
    placeholderData: keepPreviousData,
    enabled: options.enabled,
    refetchInterval: options.running ? TRACE_POLL_MS : false,
  });

/** How often the dashboard asks who is on a running run: as often as a share page says it is there. */
export const PRESENCE_POLL_MS = 10_000;

/**
 * Who is on the run, asked only while it is running. No placeholder: a list that could not be refreshed
 * is never shown as if it were current, so the caller shows the row only while this has fresh data
 * (`isPresenceFresh`). A hidden tab stops polling, and comes back with what it had.
 */
export const usePresence = (executionId: ID, running: boolean) =>
  useQuery({
    queryKey: keys.presence(executionId),
    queryFn: () => api.getPresence(executionId),
    enabled: running,
    refetchInterval: running ? PRESENCE_POLL_MS : false,
  });

export const isPresenceFresh = (dataUpdatedAt: number, now: number) => now - dataUpdatedAt <= PRESENCE_POLL_MS * 2;

export const useStatsOverview = (window: StatsWindow, live: Live = {}) =>
  useQuery({ queryKey: keys.statsOverview(window), queryFn: () => api.statsOverview(window), placeholderData: keepPreviousData, ...poll(live) });

export const useStatsTimeseries = (params: TimeseriesParams = {}, live: Live = {}) =>
  useQuery({
    queryKey: keys.statsTimeseries(params),
    queryFn: () => api.statsTimeseries(params),
    placeholderData: keepPreviousData,
    ...poll(live),
  });

export const useAnomalies = (params: AnomalyListParams = {}, live: Live = {}) =>
  useQuery({ queryKey: keys.anomalies(params), queryFn: () => api.listAnomalies(params), placeholderData: keepPreviousData, ...poll(live) });

/** One anomaly by id. Disabled while `id` is null. */
export const useAnomaly = (id: ID | null) =>
  useQuery({ queryKey: keys.anomaly(id ?? ""), queryFn: () => api.getAnomaly(id!), enabled: id !== null });

export const useInvestigations = (params: InvestigationListParams = {}, live: Live = {}) =>
  useQuery({
    queryKey: keys.investigations(params),
    queryFn: () => api.listInvestigations(params),
    placeholderData: keepPreviousData,
    ...poll(live),
  });

/**
 * The latest investigation of an execution. `data` is `null` when none exists yet: the contract's
 * 404 here is a normal state ("not investigated"), not an error.
 */
export const useInvestigation = (executionId: ID, options: { enabled?: boolean } = {}) =>
  useQuery({
    queryKey: keys.investigation(executionId),
    queryFn: async (): Promise<Investigation | null> => {
      try {
        return await api.getInvestigation(executionId);
      } catch (error) {
        if (isNotFound(error)) return null;
        throw error;
      }
    },
    refetchInterval: (query) => (isInvestigationActive(query.state.data) ? INVESTIGATION_POLL_MS : false),
    enabled: options.enabled,
  });

export function useCreateInvestigation(executionId: ID) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: InvestigationCreateBody = {}) => api.createInvestigation(executionId, body),
    onSuccess: (investigation) => {
      // Showing the queued investigation at once starts the polling above.
      client.setQueryData(keys.investigation(executionId), investigation);
      void client.invalidateQueries({ queryKey: ["investigations", "list"] });
      void client.invalidateQueries({ queryKey: keys.trace(executionId) });
      void client.invalidateQueries({ queryKey: ["executions", "list"] });
    },
  });
}

export const useReplays = (params: ReplayListParams = {}, live: { refetchInterval?: number } = {}) =>
  useQuery({ queryKey: keys.replays(params), queryFn: () => api.listReplays(params), placeholderData: keepPreviousData, ...poll(live) });

/** A replay that has not finished: waiting for a worker, or being run by one. */
export const isReplayActive = (replay: Pick<Replay, "status"> | null | undefined): boolean =>
  replay?.status === "pending" || replay?.status === "claimed";

export const useReplay = (id: ID) =>
  useQuery({
    queryKey: keys.replay(id),
    queryFn: () => api.getReplay(id),
    refetchInterval: (query) => (isReplayActive(query.state.data) ? REPLAY_POLL_MS : false),
  });

export function useCreateReplay(executionId: ID) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ReplayCreateBody) => api.createReplay(executionId, body),
    onSuccess: (replay) => {
      client.setQueryData(keys.replay(replay.id), replay);
      void client.invalidateQueries({ queryKey: ["replays", "list"] });
      void client.invalidateQueries({ queryKey: keys.trace(executionId) });
    },
  });
}

export function useUpdateAnomaly() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, status }: { id: ID; status: AnomalyStatus }) => api.updateAnomaly(id, { status }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["anomalies"] });
      void client.invalidateQueries({ queryKey: ["executions", "trace"] });
      void client.invalidateQueries({ queryKey: ["agents"] });
      void client.invalidateQueries({ queryKey: ["stats"] });
    },
  });
}
