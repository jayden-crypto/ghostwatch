"use client";

/**
 * The live view of a shared run (plan A4): the run's waterfall, kept current by the stream or, when
 * that fails, by polling (lib/live/hint-sync). Reuses the dashboard's Waterfall and StepInspector, but
 * nothing that talks to the dashboard API or links to dashboard pages.
 *
 * A hint whose `last_seq` or status has moved refetches the trace, at most once a second. When the page
 * becomes visible again (a phone after a call, a tab brought back), it refetches at once and reopens the
 * stream, because a hidden page may have been frozen and missed frames.
 *
 * Its control (plan A5) follows `control_revision` the same way: `/share/control` and
 * `/share/interventions` are refetched when it moves, and after this page's own requests.
 *
 * It says that this person is here (plan A9, lib/live/heartbeat) and shows who else is, from the answers.
 * The answers' lease says how long until the controller counts as away (A10, lib/live/handover).
 *
 * The layout follows the run-page design of 2026-12-28: people and what they did on the left, the agent's steps in
 * the middle, control and the box for instructions at the bottom. On a phone, two buttons switch between the steps
 * and the people; the box at the bottom stays.
 *
 * While the run goes on it also asks for `/share/control` every SILENCE_CHECK_MS, to say when the agent has
 * stopped asking for requests (lib/live/agent-silence).
 */
import { useQueryClient } from "@tanstack/react-query";
import { Ghost, Radio, RefreshCw, Unplug } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import { AuditTimeline } from "@/components/control/audit-timeline";
import { PersonName } from "@/components/control/person-name";
import { ControlStateBadge, NoContactBadge, StatusBadge } from "@/components/data/badges";
import { EmptyState } from "@/components/data/empty-state";
import { ErrorState } from "@/components/data/states";
import { Duration } from "@/components/data/values";
import { BrandMark } from "@/components/brand";
import { ControlBar } from "@/components/live/control-bar";
import { LiveModeBadge } from "@/components/live/live-mode-badge";
import { PeopleList } from "@/components/live/people-list";
import { HeldStep, StepCards } from "@/components/live/step-cards";
import { StepInspector, type InspectorTab } from "@/components/trace/step-inspector";
import { ROW_HEIGHT, Waterfall, WATERFALL_HEADER } from "@/components/trace/waterfall";
import { Skeleton } from "@/components/ui/skeleton";
import { isApiError } from "@/lib/api/errors";
import { shareApi } from "@/lib/api/share-client";
import type { ControlRequest, ID, RunControl, ShareSession, StreamHint, Trace } from "@/lib/api/types";
import { pluralize } from "@/lib/format";
import { stepTitleOf } from "@/lib/json";
import { hear, SILENCE_CHECK_MS, silenceOf, type Heard } from "@/lib/live/agent-silence";
import { requestKey } from "@/lib/live/handover";
import { startHeartbeat, type HeartbeatAnswer } from "@/lib/live/heartbeat";
import { startHintSync, type SyncMode } from "@/lib/live/hint-sync";
import { useSyncedQuery } from "@/lib/live/use-synced-query";
import { traceSpan } from "@/lib/trace/layout";
import { buildTree, visibleRows } from "@/lib/trace/tree";
import { treeAction } from "@/lib/trace/tree-keys";
import { cn } from "@/lib/utils";

/** One cache entry per run and seat, so joining another link never shows the previous run. */
export const traceKey = (session: Pick<ShareSession, "execution_id" | "participant">) =>
  ["share", "trace", session.execution_id, session.participant.id] as const;
export { REFETCH_GAP_MS, RETRY_ENDED_MS } from "@/lib/live/use-synced-query";
export const controlKey = (session: Pick<ShareSession, "execution_id" | "participant">) =>
  ["share", "control", session.execution_id, session.participant.id] as const;
export const interventionsKey = (session: Pick<ShareSession, "execution_id" | "participant">) =>
  ["share", "interventions", session.execution_id, session.participant.id] as const;
export const controlChangesKey = (session: Pick<ShareSession, "execution_id" | "participant">) =>
  ["share", "control-changes", session.execution_id, session.participant.id] as const;
/** The trace follows the run's events, and its status. */
const traceMark = (hint: StreamHint) => `${hint.last_seq}:${hint.execution_status}`;
/** Control and interventions follow `control_revision`, and the status: the end changes both. */
const controlMark = (hint: StreamHint) => `${hint.control_revision}:${hint.execution_status}`;
/** Every intervention of a run; a demo run has a handful. */
const fetchInterventions = () => shareApi.interventions({ limit: 200 });
/** Every change of who has control; a demo run has a handful. */
const fetchControlChanges = () => shareApi.controlChanges({ limit: 200 });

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
  offline: "No answer",
  ended: "Ended",
  revoked: "Disconnected",
};

const MODE_HINT: Record<SyncMode, string> = {
  connecting: "Opening the live connection.",
  live: "Updates arrive as they happen.",
  polling: "The live connection isn't working, so this page asks for updates every 3 seconds and keeps trying to reconnect.",
  offline: "The share server isn't answering. This page asks again every 3 seconds.",
  ended: "The run has finished. Nothing more will change.",
  revoked: "This link was revoked or has expired, so this page gets no more updates.",
};

export function SyncBadge({ mode }: { mode: SyncMode }) {
  const Icon = mode === "polling" ? RefreshCw : mode === "revoked" || mode === "offline" ? Unplug : Radio;
  return (
    <span
      data-testid="sync-badge"
      data-mode={mode}
      title={MODE_HINT[mode]}
      className={cn(
        "inline-flex items-center gap-1.5 text-xs font-medium whitespace-nowrap",
        mode === "live" && "text-running",
        mode === "polling" && "text-timed-out",
        (mode === "connecting" || mode === "ended") && "text-fg-muted",
        (mode === "revoked" || mode === "offline") && "text-failed",
      )}
    >
      <Icon className="size-3" aria-hidden />
      {MODE_LABEL[mode]}
    </span>
  );
}

export function LiveRun({ session }: { session: ShareSession }) {
  const key = useMemo(() => traceKey(session), [session]);
  /** The newest hint, shared by every query of the view. */
  const seen = useRef<StreamHint | null>(null);
  const latest = useCallback(() => seen.current, []);
  const [mode, setMode] = useState<SyncMode>("connecting");
  const ended = mode === "ended";
  const synced = useSyncedQuery({ key, fetch: shareApi.trace, markOf: traceMark, latest, ended });
  const trace = synced.query;
  const { onHint: traceHint, reload: reloadTrace } = synced;
  const controlKeyOf = useMemo(() => controlKey(session), [session]);
  const interventionsKeyOf = useMemo(() => interventionsKey(session), [session]);
  const [heard, setHeard] = useState<Heard | null>(null);
  const fetchControl = useCallback(async () => {
    const sentAt = performance.now();
    const control = await shareApi.control();
    const receivedAt = performance.now();
    setHeard((before) => hear(before, control, sentAt, receivedAt));
    return control;
  }, []);
  const controlSync = useSyncedQuery({ key: controlKeyOf, fetch: fetchControl, markOf: controlMark, latest, ended });
  const interventionsSync = useSyncedQuery({ key: interventionsKeyOf, fetch: fetchInterventions, markOf: controlMark, latest, ended });
  const changesKeyOf = useMemo(() => controlChangesKey(session), [session]);
  const changesSync = useSyncedQuery({ key: changesKeyOf, fetch: fetchControlChanges, markOf: controlMark, latest, ended });
  const { onHint: controlHint, reload: reloadControl, refresh: refreshControl } = controlSync;
  const { onHint: interventionsHint, reload: reloadInterventions } = interventionsSync;
  const { onHint: changesHint, reload: reloadChanges } = changesSync;
  const reloadControlAndInterventions = useCallback(() => {
    reloadControl();
    reloadInterventions();
    reloadChanges();
  }, [reloadControl, reloadInterventions, reloadChanges]);
  const queryClient = useQueryClient();
  const showControl = useCallback(
    (control: RunControl) => {
      queryClient.setQueryData(controlKeyOf, control);
      reloadControlAndInterventions();
    },
    [queryClient, controlKeyOf, reloadControlAndInterventions],
  );

  useEffect(() => {
    const sync = startHintSync({
      api: shareApi,
      onHint(hint) {
        seen.current = hint;
        traceHint();
        controlHint();
        interventionsHint();
        changesHint();
      },
      onMode: setMode,
    });
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      reloadTrace();
      reloadControlAndInterventions();
      sync.resync();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("online", onVisible);
    window.addEventListener("offline", sync.connectionLost);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("online", onVisible);
      window.removeEventListener("offline", sync.connectionLost);
      sync.stop();
    };
  }, [traceHint, reloadTrace, controlHint, interventionsHint, changesHint, reloadControlAndInterventions]);

  const [heartbeatGone, setHeartbeatGone] = useState<string | null>(null);
  const signedOut =
    mode === "revoked" || heartbeatGone === key.join() || (trace.isError && isApiError(trace.error) && trace.error.code === "unauthorized");
  const controllerId = controlSync.query.data?.controller?.id ?? null;
  const requests = controllerId === session.participant.id ? controlSync.query.data?.control_requests : undefined;
  const { answer: here, resync: resyncHeartbeat } = useHeartbeat(
    key.join(),
    signedOut,
    setHeartbeatGone,
    controllerId,
    requests ?? NO_REQUESTS,
  );
  const running = trace.data?.execution.status === "running" && mode !== "ended";
  const silence = heard?.runId === session.execution_id ? silenceOf(heard) : null;
  const checkSilence = running && !signedOut && controlSync.query.data?.controllable === true;
  useEffect(() => {
    if (!checkSilence) return;
    const timer = setInterval(refreshControl, SILENCE_CHECK_MS);
    return () => clearInterval(timer);
  }, [checkSilence, refreshControl]);
  /** The lease counts for the controller `/share/control` names only: an answer about an earlier one is dropped. */
  const lease = here && here.owner === controllerId ? { ms: here.presence.lease_remaining_ms, receivedAt: here.receivedAt } : null;
  const present = useMemo(
    () => (here ? { ids: new Set(here.presence.people.map((person) => person.id)), checked: here.checked } : null),
    [here],
  );
  const answered = useCallback(
    (control: RunControl) => {
      showControl(control);
      // The answer says who has control now. If that is somebody else, the lease this page has may be older
      // than their last heartbeat (they came back just before the click): ask again rather than wait 10 s.
      if (control.controller !== null && control.controller.id !== session.participant.id) resyncHeartbeat();
    },
    [showControl, session.participant.id, resyncHeartbeat],
  );
  const checkedAway = useRef<number | null>(null);
  const checkAway = useCallback(
    (receivedAt: number) => {
      // Once per answer: if the next one still has a lease left, the controller came back.
      if (checkedAway.current === receivedAt) return;
      checkedAway.current = receivedAt;
      resyncHeartbeat();
    },
    [resyncHeartbeat],
  );

  const [view, setView] = useState<View>("steps");
  const over = trace.data !== undefined && (trace.data.execution.status !== "running" || ended);
  const control = controlSync.query.data;
  const controlled = running && control?.controllable ? control : null;

  const badges = (
    <>
      <LiveModeBadge />
      <SyncBadge mode={signedOut ? "revoked" : mode} />
    </>
  );
  const notice = signedOut ? (
    <p role="status" className="mx-4 mt-3 rounded-md border border-failed/40 bg-failed/5 px-3 py-2 text-sm text-fg md:mx-6">
      This link was revoked or has expired, so this page gets no more updates. Ask whoever shared it for a new one.
    </p>
  ) : mode === "offline" ? (
    <p role="status" className="mx-4 mt-3 rounded-md border border-timed-out/40 bg-timed-out/5 px-3 py-2 text-sm text-fg md:mx-6">
      The share server isn&apos;t answering, so what you see here may be out of date. Trying again every 3 seconds.
    </p>
  ) : null;

  return (
    <div className="flex h-full min-h-[32rem] flex-col md:flex-row">
      <div
        className={cn(
          "flex flex-col gap-5 overflow-y-auto p-4 md:w-72 md:shrink-0 md:px-5",
          "max-md:order-2 max-md:min-h-0 max-md:flex-1",
          view === "steps" && "max-md:hidden",
        )}
      >
        <p className="flex items-center gap-2.5 text-sm font-semibold max-md:hidden">
          <BrandMark className="size-5" />
          Ghostwatch
        </p>
        <div className="flex flex-col gap-2">
          {!signedOut && here === null && <p className="text-13 text-fg-subtle">Could not check who is here. Trying again.</p>}
          {!signedOut && here && (
            <PeopleList people={here.presence.people} controllerId={running ? controllerId : null} youId={session.participant.id} />
          )}
          <p className="text-xs text-fg-subtle">
            You joined as <PersonName person={session.participant} />, with a {session.participant.role} link.
          </p>
        </div>

        {trace.data && !signedOut && control?.controllable && (
          <section aria-labelledby="audit-heading" className="flex flex-col gap-1">
            <h2 id="audit-heading" className="text-xs font-semibold text-fg-muted">
              Who did what
            </h2>
            {interventionsSync.query.data ? (
              <AuditTimeline
                rows={interventionsSync.query.data.items}
                total={interventionsSync.query.data.total}
                changes={changesSync.query.data?.items}
                changesError={changesSync.query.data ? null : changesSync.query.error}
                ended={over}
                newestFirst
              />
            ) : interventionsSync.query.error ? (
              <ErrorState compact error={interventionsSync.query.error} onRetry={reloadInterventions} title="The history could not be loaded" />
            ) : (
              <Skeleton className="h-4 w-full" />
            )}
            <p className="mt-1 text-xs text-fg-subtle">Event numbers point into the run&apos;s event log, which the Ghostwatch dashboard shows.</p>
          </section>
        )}
      </div>

      {/* On a phone the pane's two parts are laid out with the people: the steps, or the people, then the control box. */}
      <div className="max-md:contents md:my-2 md:mr-2 md:flex md:min-w-0 md:flex-1 md:flex-col md:overflow-hidden md:rounded-[14px] md:border md:border-line-subtle md:bg-background">
        {trace.data ? (
          <RunBody
            trace={trace.data}
            control={controlled}
            silent={checkSilence && silence !== null}
            badges={badges}
            notice={notice}
            view={view}
            onView={setView}
          />
        ) : (
          <div className={cn("flex min-h-0 flex-col max-md:order-1 max-md:bg-background md:flex-1", view === "steps" && "flex-1")}>
            <TopBar badges={badges}>
              <p className="text-[15px] leading-snug font-semibold">Shared run</p>
            </TopBar>
            <ViewSwitch view={view} onView={setView} />
            {notice}
            <div className={cn("p-4 md:p-6", view === "people" && "max-md:hidden")}>
              {trace.isError && !signedOut ? (
                <ErrorState error={trace.error} onRetry={() => void trace.refetch()} title="The run could not be loaded" />
              ) : trace.isPending ? (
                <RunSkeleton />
              ) : null}
            </div>
          </div>
        )}

        {trace.data && !signedOut && (
          <div className="shrink-0 px-3 pt-2 pb-3 max-md:order-3 max-md:bg-background md:px-6 md:pb-4">
            <ControlBar
              session={session}
              control={control}
              controlError={controlSync.query.error}
              onRetryControl={reloadControl}
              instructions={(interventionsSync.query.data?.items ?? []).filter((row) => row.action === "instruct")}
              instructionsError={interventionsSync.query.data ? null : interventionsSync.query.error}
              onRetryInstructions={reloadInterventions}
              ended={over}
              onSent={reloadControlAndInterventions}
              onControl={answered}
              silence={silence}
              lease={lease}
              present={present}
              onCheckAway={checkAway}
            />
          </div>
        )}
      </div>
    </div>
  );
}

function TopBar({ children, badges }: { children: ReactNode; badges: ReactNode }) {
  return (
    <div className="flex min-h-14 shrink-0 items-center gap-3 border-b border-line-subtle px-4 py-2 md:px-6">
      <div className="min-w-0 flex-1">{children}</div>
      <div className="flex shrink-0 items-center gap-3 max-sm:flex-col max-sm:items-end max-sm:gap-1">{badges}</div>
    </div>
  );
}

type View = "steps" | "people";

/** On a phone there is room for the steps or the people, not for both. */
function ViewSwitch({ view, onView }: { view: View; onView: (view: View) => void }) {
  return (
    <div role="group" aria-label="What to show" className="mx-4 mt-3 flex shrink-0 rounded-lg bg-surface p-0.5 md:hidden">
      {(["steps", "people"] as const).map((name) => (
        <button
          key={name}
          type="button"
          aria-pressed={view === name}
          onClick={() => onView(name)}
          className={cn("h-9 flex-1 rounded-md text-13 text-fg-muted", view === name && "bg-hover font-medium text-fg")}
        >
          {name === "steps" ? "Steps" : "People"}
        </button>
      ))}
    </div>
  );
}

/** The same steps, as the agent's own units of work or along the time axis. */
function LayoutSwitch({ timeline, onChange }: { timeline: boolean; onChange: (timeline: boolean) => void }) {
  return (
    <div role="group" aria-label="Show the steps as" className="mx-4 mb-2 flex shrink-0 justify-end gap-1 md:mx-6">
      {[false, true].map((value) => (
        <button
          key={String(value)}
          type="button"
          aria-pressed={timeline === value}
          onClick={() => onChange(value)}
          className={cn("h-7 rounded-md px-2.5 text-xs text-fg-muted hover:text-fg", timeline === value && "bg-surface font-medium text-fg")}
        >
          {value ? "Timeline" : "Cards"}
        </button>
      ))}
    </div>
  );
}

const NO_REQUESTS: ControlRequest[] = [];

/**
 * A heartbeat answer, with who had control by `/share/control` when it arrived (its lease is about them),
 * and the requests for control this page had seen when it was sent (`requestKey`).
 */
type OwnedAnswer = HeartbeatAnswer & { owner: ID | null; checked: ReadonlySet<string> };

/**
 * Heartbeats for one seat, from the moment the page shows it until it is signed out. `answer` is undefined
 * until the first answer and null after a failed one; answers for an earlier seat are never returned.
 * When who has control changes, it asks again at once, since the lease it has is about somebody else. So it
 * does when somebody asks the person with control for it (`requests`), to find out at once whether they are here.
 */
function useHeartbeat(
  seat: string,
  signedOut: boolean,
  onGone: (seat: string) => void,
  controllerId: ID | null,
  requests: readonly ControlRequest[],
): { answer: OwnedAnswer | null | undefined; resync: () => void } {
  const [answer, setAnswer] = useState<{ seat: string; value: OwnedAnswer | null }>();
  const heartbeatRef = useRef<{ resync(): void } | null>(null);
  const owner = useRef(controllerId);
  /** When this page first saw each request it is showing, by `requestKey`. */
  const seen = useRef(new Map<string, number>());
  useEffect(() => {
    owner.current = controllerId;
    heartbeatRef.current?.resync();
  }, [controllerId]);
  useEffect(() => {
    if (signedOut) return;
    const heartbeat = startHeartbeat({
      api: shareApi,
      onPresence: (value) =>
        setAnswer({
          seat,
          value: value && {
            ...value,
            owner: owner.current,
            checked: new Set([...seen.current].filter(([, at]) => at <= value.sentAt).map(([request]) => request)),
          },
        }),
      onUnauthorized: () => onGone(seat),
    });
    heartbeatRef.current = heartbeat;
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      // A hidden page sent nothing, so what it showed may be minutes old: nothing until the new answer.
      setAnswer(undefined);
      heartbeat.resync();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      heartbeat.stop();
      heartbeatRef.current = null;
    };
  }, [seat, signedOut, onGone]);
  const requestKeys = requests.map(requestKey).join("\n");
  useEffect(() => {
    const keys = new Set(requestKeys ? requestKeys.split("\n") : []);
    for (const request of [...seen.current.keys()]) if (!keys.has(request)) seen.current.delete(request);
    const fresh = [...keys].filter((request) => !seen.current.has(request));
    const now = Date.now();
    for (const request of fresh) seen.current.set(request, now);
    if (fresh.length > 0) heartbeatRef.current?.resync();
  }, [requestKeys]);
  const resync = useCallback(() => heartbeatRef.current?.resync(), []);
  return { answer: answer?.seat === seat ? answer.value : undefined, resync };
}

function RunSkeleton() {
  return (
    <div role="group" aria-busy="true" aria-label="Loading the run" className="flex flex-col gap-3">
      <Skeleton className="h-6 w-56" />
      <Skeleton className="h-3 w-72" />
      {Array.from({ length: 6 }, (_, index) => (
        <Skeleton key={index} className="h-5" style={{ width: `${40 + ((index * 23) % 50)}%` }} />
      ))}
    </div>
  );
}

function RunBody({
  trace,
  control,
  silent,
  badges,
  notice,
  view,
  onView,
}: {
  trace: Trace;
  /** Its control, while the run goes on and can be controlled. */
  control: RunControl | null;
  /** Its agent has gone silent, so "Running" is only what it last reported. */
  silent: boolean;
  badges: ReactNode;
  notice: ReactNode;
  view: View;
  onView: (view: View) => void;
}) {
  const controlState = control?.state ?? null;
  const { execution, steps } = trace;
  const running = execution.status === "running";
  /** The step the pause holds back, as the next line of the list. Not if it is in the list already. */
  const next = controlState === "paused" ? (control?.held_before ?? null) : null;
  const heldBefore = next && !steps.some((step) => step.status === "running" && step.name === next.name) ? next : null;
  const now = useTicker(running);
  /** Whoever saw it running sees it to its end: the last steps arrive together with it. A run that was over starts at the top. */
  const [follow] = useState(running);
  const tree = useMemo(() => buildTree(steps), [steps]);
  const [collapsed, setCollapsed] = useState<ReadonlySet<ID>>(new Set());
  const [selectedId, setSelectedId] = useState<ID | null>(null);
  const [cursorId, setCursorId] = useState<ID | null>(null);
  const [tab, setTab] = useState<InspectorTab>("overview");
  const rows = useMemo(() => visibleRows(tree, collapsed), [tree, collapsed]);
  /** Only an agent that names its steps for people gets cards; every other run is shown on its timeline. */
  const hasCards = tree.roots.some((node) => stepTitleOf(node.step) !== null);
  const [timeline, setTimeline] = useState(false);
  const asCards = hasCards && !timeline;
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
  const select = useCallback((stepId: ID) => {
    setCursorId(stepId);
    setSelectedId(stepId);
  }, []);
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const action = treeAction(event.key, rows, cursorId);
    if (!action) return;
    event.preventDefault();
    if (action.do === "close") setSelectedId(null);
    else if (action.do === "toggle") toggle(action.stepId);
    // With the inspector open, it follows the cursor, as on the trace page.
    else if (action.do === "inspect" || selected) select(action.stepId);
    else setCursorId(action.stepId);
  };

  return (
    <section
      aria-label="The shared run"
      className={cn("flex min-h-0 flex-col max-md:order-1 max-md:bg-background md:flex-1", view === "steps" && "flex-1")}
    >
      <TopBar badges={badges}>
        <h1 className="truncate text-[15px] leading-snug font-semibold" title={execution.agent_name}>
          {execution.agent_name}
        </h1>
        <div className="flex flex-wrap items-center gap-x-3 text-xs">
          {silent ? <NoContactBadge /> : <StatusBadge status={execution.status} />}
          {controlState !== null && controlState !== "running" && <ControlStateBadge state={controlState} />}
          <span className="text-fg-muted">
            <Duration ms={elapsed} /> · {pluralize(execution.step_count, "step")}
          </span>
        </div>
      </TopBar>
      <ViewSwitch view={view} onView={onView} />
      {notice}
      {steps.length === 0 ? (
        <div className={cn("p-4 md:p-6", view === "people" && "max-md:hidden")}>
          <EmptyState
            icon={Ghost}
            title="No steps yet"
            description={
              running
                ? "The run has started but has not reported a step yet. They appear here as they happen."
                : `The run ended with status ${execution.status} without recording a single step.`
            }
          />
        </div>
      ) : (
        <div className={cn("relative mt-3 flex min-h-0 flex-1 overflow-hidden", view === "people" && "max-md:hidden")}>
          <div className="flex min-w-0 flex-1 flex-col">
            {hasCards && <LayoutSwitch timeline={timeline} onChange={setTimeline} />}
            <div
              className="min-h-0 flex-1"
              // As tall as its steps, so that the held one follows right after the last of them.
              style={heldBefore && !asCards ? { flex: `0 1 ${WATERFALL_HEADER + rows.length * ROW_HEIGHT}px` } : undefined}
            >
              {asCards ? (
                <StepCards
                  roots={tree.roots}
                  held={heldBefore}
                  nowOffset={running ? nowOffset : null}
                  selectedId={selected?.step.id ?? null}
                  onSelect={select}
                  followEnd={follow}
                />
              ) : (
                <Waterfall
                  rows={rows}
                  span={span}
                  nowOffset={running ? nowOffset : null}
                  selectedId={selected?.step.id ?? null}
                  cursorId={cursorId}
                  highlighted={EMPTY}
                  onSelect={select}
                  onToggle={toggle}
                  onKeyDown={onKeyDown}
                  focusRequest={null}
                  followEnd={follow}
                />
              )}
            </div>
            {heldBefore && !asCards && <HeldStep step={heldBefore} className="mx-3 mt-1 md:mx-4" />}
          </div>
          {selected && (
            <StepInspector
              step={selected.step}
              attempts={selected.attempts}
              tab={tab}
              onTabChange={setTab}
              onClose={() => setSelectedId(null)}
              onSelectStep={select}
            />
          )}
        </div>
      )}
    </section>
  );
}

const EMPTY: ReadonlySet<ID> = new Set();
