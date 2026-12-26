"use client";

/**
 * The live view of a shared run (plan A4): the run's waterfall, kept current by the stream or, when
 * that fails, by polling (lib/live/hint-sync). Reuses the dashboard's Waterfall and StepInspector, but
 * nothing that talks to the dashboard API or links to dashboard pages.
 *
 * A hint whose `last_seq` or status has moved refetches the trace, at most once a second. When the page
 * becomes visible again (a phone after a call, a tab brought back), it refetches at once and reopens the
 * stream, because a hidden page may have been frozen and missed frames.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Ghost, Radio, RefreshCw, Unplug } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { StatusBadge } from "@/components/data/badges";
import { EmptyState } from "@/components/data/empty-state";
import { ErrorState } from "@/components/data/states";
import { Duration } from "@/components/data/values";
import { StepInspector, type InspectorTab } from "@/components/trace/step-inspector";
import { Waterfall } from "@/components/trace/waterfall";
import { Skeleton } from "@/components/ui/skeleton";
import { isApiError } from "@/lib/api/errors";
import { shareApi } from "@/lib/api/share-client";
import type { ID, ShareSession, StreamHint, Trace } from "@/lib/api/types";
import { pluralize } from "@/lib/format";
import { startHintSync, type SyncMode } from "@/lib/live/hint-sync";
import { traceSpan } from "@/lib/trace/layout";
import { buildTree, visibleRows } from "@/lib/trace/tree";
import { cn } from "@/lib/utils";

/** One cache entry per run and seat, so joining another link never shows the previous run. */
export const traceKey = (session: Pick<ShareSession, "execution_id" | "participant">) =>
  ["share", "trace", session.execution_id, session.participant.id] as const;
/** The least time between two trace refetches caused by hints. */
export const REFETCH_GAP_MS = 1_000;
/** How often a run the sync saw end is refetched, while the trace on screen still disagrees. */
export const RETRY_ENDED_MS = 3_000;

function useTicker(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(timer);
  }, [active]);
  return now;
}

const MODE_LABEL: Record<SyncMode, string> = {
  connecting: "Connecting",
  live: "Live",
  polling: "Polling",
  ended: "Ended",
  revoked: "Disconnected",
};

const MODE_HINT: Record<SyncMode, string> = {
  connecting: "Opening the live connection.",
  live: "Updates arrive as they happen.",
  polling: "The live connection isn't working, so this page asks for updates every 3 seconds and keeps trying to reconnect.",
  ended: "The run has finished. Nothing more will change.",
  revoked: "This link was revoked or has expired, so this page gets no more updates.",
};

export function SyncBadge({ mode }: { mode: SyncMode }) {
  const Icon = mode === "polling" ? RefreshCw : mode === "revoked" ? Unplug : Radio;
  return (
    <span
      data-testid="sync-badge"
      data-mode={mode}
      title={MODE_HINT[mode]}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-sm border px-1.5 py-0.5 text-xs font-medium",
        mode === "live" && "border-running/50 text-running",
        mode === "polling" && "border-timed-out/50 text-timed-out",
        (mode === "connecting" || mode === "ended") && "border-line text-fg-muted",
        mode === "revoked" && "border-failed/50 text-failed",
      )}
    >
      <Icon className="size-3" aria-hidden />
      {MODE_LABEL[mode]}
    </span>
  );
}

/** Runs `fn` at most once per `gap` ms; a call inside the gap runs once when it is over. */
function useThrottled(fn: () => void, gap: number): () => void {
  const last = useRef(0);
  const pending = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const latest = useRef(fn);
  useEffect(() => {
    latest.current = fn;
  }, [fn]);
  useEffect(() => () => clearTimeout(pending.current), []);
  return useCallback(() => {
    if (pending.current !== undefined) return;
    const wait = last.current + gap - Date.now();
    const run = () => {
      pending.current = undefined;
      last.current = Date.now();
      latest.current();
    };
    if (wait <= 0) run();
    else pending.current = setTimeout(run, wait);
  }, [gap]);
}

export function LiveRun({ session }: { session: ShareSession }) {
  const queryClient = useQueryClient();
  const key = useMemo(() => traceKey(session), [session]);
  /** The newest hint, and the `last_seq` that was newest when the trace on screen was asked for. */
  const seen = useRef<StreamHint | null>(null);
  const fetchedFor = useRef<number | null>(null);
  const trace = useQuery({
    queryKey: key,
    queryFn: async () => {
      const asked = seen.current?.last_seq ?? null;
      const result = await shareApi.trace();
      fetchedFor.current = asked;
      return result;
    },
  });
  const [mode, setMode] = useState<SyncMode>("connecting");

  /**
   * Whether the trace on screen is behind the newest hint. Decided from the trace itself, not from the
   * hint before, so a refetch that failed is tried again on the next hint (pings included).
   */
  const isBehind = useCallback(() => {
    const hint = seen.current;
    if (hint === null) return false;
    if (queryClient.getQueryState(key)?.status === "error") return true;
    const shown = queryClient.getQueryData<Trace>(key);
    return shown !== undefined && (shown.execution.status !== hint.execution_status || fetchedFor.current !== hint.last_seq);
  }, [queryClient, key]);

  const refetchTrace = useThrottled(
    // A refetch still on its way is left to finish: cancelling it for the next hint would, on a connection
    // slower than REFETCH_GAP_MS, mean none ever lands. The effect below catches up once it does.
    useCallback(() => void queryClient.invalidateQueries({ queryKey: key }, { cancelRefetch: false }), [queryClient, key]),
    REFETCH_GAP_MS,
  );

  // A hint that came while a refetch was on its way is caught up once that refetch lands.
  const landed = trace.dataUpdatedAt;
  useEffect(() => {
    if (landed && isBehind()) refetchTrace();
  }, [landed, isBehind, refetchTrace]);

  // After the last hint (the run ended) nothing else prompts a refetch, so keep trying until it lands.
  const ended = mode === "ended";
  useEffect(() => {
    if (!ended) return;
    const timer = setInterval(() => {
      if (isBehind()) refetchTrace();
    }, RETRY_ENDED_MS);
    return () => clearInterval(timer);
  }, [ended, isBehind, refetchTrace]);

  useEffect(() => {
    const sync = startHintSync({
      api: shareApi,
      onHint(hint) {
        seen.current = hint;
        if (isBehind()) refetchTrace();
        // control_revision drives /share/control and /share/interventions, which arrive with A5 and A6.
      },
      onMode: setMode,
    });
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      // A request from before the page was hidden may hang (a phone after a call), so this one replaces it.
      void queryClient.invalidateQueries({ queryKey: key });
      sync.resync();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      sync.stop();
    };
  }, [queryClient, key, isBehind, refetchTrace]);

  const signedOut = mode === "revoked" || (trace.isError && isApiError(trace.error) && trace.error.code === "unauthorized");

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-fg-muted">
        <p>
          You joined as <span className="text-fg">{session.participant.display_name}</span>{" "}
          <span className="text-fg-subtle">(name not verified)</span>, with a {session.participant.role} link.
        </p>
        <span className="ml-auto">
          <SyncBadge mode={signedOut ? "revoked" : mode} />
        </span>
      </div>

      {signedOut && (
        <p role="status" className="rounded-md border border-failed/40 bg-failed/5 px-3 py-2 text-sm text-fg">
          This link was revoked or has expired, so this page gets no more updates. Ask whoever shared it for a new one.
        </p>
      )}

      {trace.data ? (
        <RunBody trace={trace.data} />
      ) : trace.isError && !signedOut ? (
        <ErrorState error={trace.error} onRetry={() => void trace.refetch()} title="The run could not be loaded" />
      ) : trace.isPending ? (
        <RunSkeleton />
      ) : null}
    </div>
  );
}

function RunSkeleton() {
  return (
    <div aria-busy="true" aria-label="Loading the run" className="flex flex-col gap-3">
      <Skeleton className="h-6 w-56" />
      <Skeleton className="h-3 w-72" />
      {Array.from({ length: 6 }, (_, index) => (
        <Skeleton key={index} className="h-5" style={{ width: `${40 + ((index * 23) % 50)}%` }} />
      ))}
    </div>
  );
}

function RunBody({ trace }: { trace: Trace }) {
  const { execution, steps } = trace;
  const running = execution.status === "running";
  const now = useTicker(running);
  const tree = useMemo(() => buildTree(steps), [steps]);
  const [collapsed, setCollapsed] = useState<ReadonlySet<ID>>(new Set());
  const [selectedId, setSelectedId] = useState<ID | null>(null);
  const [tab, setTab] = useState<InspectorTab>("overview");
  const rows = useMemo(() => visibleRows(tree, collapsed), [tree, collapsed]);
  const selected = selectedId ? (tree.byId.get(selectedId) ?? null) : null;
  const span = traceSpan(execution, steps, now);
  const nowOffset = now - Date.parse(execution.started_at);
  const elapsed = running ? Math.max(0, nowOffset) : execution.duration_ms;
  const toggle = useCallback(
    (stepId: ID) =>
      setCollapsed((current) => {
        const next = new Set(current);
        if (!next.delete(stepId)) next.add(stepId);
        return next;
      }),
    [],
  );

  return (
    <section aria-label="The shared run" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-lg font-semibold tracking-tight">{execution.agent_name}</h1>
        <StatusBadge status={execution.status} />
        <span className="text-sm text-fg-muted">
          <Duration ms={elapsed} /> · {pluralize(execution.step_count, "step")}
        </span>
      </div>
      {steps.length === 0 ? (
        <EmptyState
          icon={Ghost}
          title="No steps yet"
          description={
            running
              ? "The run has started but has not reported a step yet. They appear here as they happen."
              : `The run ended with status ${execution.status} without recording a single step.`
          }
        />
      ) : (
        <div className="flex h-[60vh] min-h-80 overflow-hidden rounded-md border border-line">
          <div className="min-w-0 flex-1">
            <Waterfall
              rows={rows}
              span={span}
              nowOffset={nowOffset}
              selectedId={selected?.step.id ?? null}
              cursorId={selected?.step.id ?? null}
              highlighted={EMPTY}
              onSelect={setSelectedId}
              onToggle={toggle}
              focusRequest={null}
            />
          </div>
          {selected && (
            <StepInspector
              step={selected.step}
              attempts={selected.attempts}
              tab={tab}
              onTabChange={setTab}
              onClose={() => setSelectedId(null)}
              onSelectStep={setSelectedId}
            />
          )}
        </div>
      )}
    </section>
  );
}

const EMPTY: ReadonlySet<ID> = new Set();
