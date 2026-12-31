"use client";

/**
 * The control room, after the design of 2026-12-28: every agent with the runs it has going, who can steer them, and
 * what is wrong with them. Everything comes from `/agents`, `/executions`, a run's `/control` and `/anomalies`.
 *
 * A run needs attention when somebody has asked for a pause or one is holding it (somebody has to resume it), when its
 * pause has expired, when its agent has gone silent, or when a rule has raised an anomaly on it that is still open. The dashboard has no user of its own, so nothing here says "you".
 */
import { Blocks, ChevronRight, CirclePause, Hourglass, TimerOff, TriangleAlert, Unplug } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { PersonName } from "@/components/control/person-name";
import { ControlStateBadge, NoContactBadge, StatusBadge } from "@/components/data/badges";
import { EmptyState } from "@/components/data/empty-state";
import { ErrorState } from "@/components/data/states";
import { Duration, Timestamp } from "@/components/data/values";
import { Page } from "@/components/shell/page";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { LIST_POLL_MS, useAgents, useAnomalies, useExecutions, useRunningControls, type WatchedControl } from "@/lib/api/hooks";
import type { Agent, Anomaly, ControlState, ExecutionSummary, ID } from "@/lib/api/types";
import { formatCount, pluralize, shortId } from "@/lib/format";
import { silenceOf, type Silence } from "@/lib/live/agent-silence";
import { useElapsed } from "@/lib/use-now";
import { useUrlState } from "@/lib/use-url-state";
import { cn } from "@/lib/utils";

const LIVE = { refetchInterval: LIST_POLL_MS };
/** Each run shown costs a request for its control every few seconds, so the rest are behind a link. */
export const RUNS_SHOWN = 30;

const HOLDS: ReadonlySet<ControlState | null> = new Set(["pause_requested", "paused", "pause_expired"] as const);

/** Null for a run that can't be controlled: its agent never asks for requests. */
const silence = (watched: WatchedControl | undefined): Silence | null => (watched?.control.controllable ? silenceOf(watched.heard) : null);

const needsAttention = (watched: WatchedControl | undefined, anomalies: Anomaly[]): boolean =>
  HOLDS.has(watched?.control.state ?? null) || silence(watched) !== null || anomalies.length > 0;

const Elapsed = ({ since }: { since: string }) => <Duration ms={useElapsed(since)} />;

function Issue({ icon: Icon, tone, detail, children }: { icon: typeof CirclePause; tone: string; detail?: ReactNode; children: ReactNode }) {
  return (
    <div className="mt-2 flex items-start gap-2">
      <Icon className={cn("mt-0.5 size-4 shrink-0", tone)} aria-hidden="true" />
      <div className="min-w-0">
        <p className="wrap-anywhere">{children}</p>
        {detail && <p className="text-xs text-fg-subtle">{detail}</p>}
      </div>
    </div>
  );
}

function RunRow({ run, watched, anomalies }: { run: ExecutionSummary; watched: WatchedControl | undefined; anomalies: Anomaly[] }) {
  const control = watched?.control;
  const silent = silence(watched);
  const steered = control?.controllable === true && control.state !== null && control.state !== "running";
  return (
    <li
      data-testid="control-room-run"
      className="relative flex items-start gap-x-4 border-t border-line-subtle px-4 py-3 transition-colors duration-150 focus-within:bg-raised/50 hover:bg-raised/50 max-md:flex-wrap max-md:gap-y-1.5"
    >
      <span className="w-32 shrink-0 pt-px">{silent ? <NoContactBadge /> : steered ? <ControlStateBadge state={control.state!} /> : <StatusBadge status={run.status} />}</span>
      <div className="min-w-0 flex-1 max-md:order-last max-md:basis-full">
        <Link href={`/executions/${run.id}`} title={run.id} className="font-mono text-13 font-medium after:absolute after:inset-0">
          {shortId(run.id)}
        </Link>
        <p className="text-xs text-fg-subtle">
          {pluralize(run.step_count, "step")}
          {control?.held_before && (
            <>
              {" · held right before "}
              <span className="font-mono text-fg-muted wrap-anywhere">{control.held_before.name}</span>
            </>
          )}
        </p>
        {silent && (
          <Issue
            icon={Unplug}
            tone="text-timed-out"
            detail={silent.lastPollAt && <>Last heard from <Timestamp value={silent.lastPollAt} /></>}
          >
            The agent has stopped answering. It may have been killed, or its connection is down
          </Issue>
        )}
        {control?.state === "pause_requested" && (
          <Issue icon={Hourglass} tone="text-timed-out" detail="It takes effect before the agent's next step">
            Somebody asked for a pause
          </Issue>
        )}
        {control?.state === "paused" && (
          <Issue icon={CirclePause} tone="text-timed-out" detail={control.paused_since && <>Held for <Elapsed since={control.paused_since} /></>}>
            Waiting for somebody to resume it
          </Issue>
        )}
        {control?.state === "pause_expired" && (
          <Issue icon={TimerOff} tone="text-timed-out" detail="Tools with side effects stay blocked until somebody resumes it">
            Its pause ran out, so the agent went on
          </Issue>
        )}
        {anomalies.map((anomaly) => (
          <Issue key={anomaly.id} icon={TriangleAlert} tone="text-sev-high" detail={<>Found <Timestamp value={anomaly.detected_at} /></>}>
            <Link href={`/executions/${run.id}?anomaly=${anomaly.id}`} className="relative z-10 rounded-sm underline-offset-2 hover:underline">
              {anomaly.title}
            </Link>
          </Issue>
        ))}
      </div>
      <span className="w-56 shrink-0 text-xs text-fg-muted wrap-anywhere max-md:order-last max-md:w-auto max-md:basis-full">
        {control === undefined ? null : !control.controllable ? (
          "Can't be controlled"
        ) : control.controller ? (
          <>
            <PersonName person={control.controller} /> has control
          </>
        ) : (
          "Nobody has control"
        )}
      </span>
      <span className="w-16 shrink-0 text-right max-md:ml-auto">
        <Elapsed since={run.started_at} />
      </span>
      <ChevronRight className="mt-0.5 size-4 shrink-0 text-fg-subtle" aria-hidden="true" />
    </li>
  );
}

const LAST_RUN = { completed: "completed", failed: "failed", timed_out: "timed out", running: "is running" } as const;

/** What an agent without a run on screen did last. */
function LastRun({ agent }: { agent: Agent }) {
  const last = agent.stats.last_execution;
  if (!last) return <p className="border-t border-line-subtle px-4 py-3 text-fg-muted">It has never run.</p>;
  return (
    <div className="relative flex items-center gap-4 border-t border-line-subtle px-4 py-3 transition-colors duration-150 hover:bg-raised/50">
      <Link href={`/executions/${last.id}`} className="min-w-0 flex-1 text-fg-muted after:absolute after:inset-0">
        No live runs. The last one {LAST_RUN[last.status]} <Timestamp value={last.ended_at ?? last.started_at} />.
      </Link>
      <ChevronRight className="size-4 shrink-0 text-fg-subtle" aria-hidden="true" />
    </div>
  );
}

function Filter({ needs, count, onChange }: { needs: boolean; count: number; onChange: (needs: boolean) => void }) {
  const button = "flex h-7 items-center gap-1.5 rounded-md px-3 text-13 text-fg-muted hover:text-fg";
  return (
    <div role="group" aria-label="Show" className="flex rounded-lg bg-surface p-0.5">
      <button type="button" aria-pressed={!needs} onClick={() => onChange(false)} className={cn(button, !needs && "bg-hover font-medium text-fg")}>
        All
      </button>
      <button type="button" aria-pressed={needs} onClick={() => onChange(true)} className={cn(button, needs && "bg-hover font-medium text-fg")}>
        Needs attention{" "}
        <span className={cn("num rounded-full px-1.5 text-xs font-medium", count > 0 ? "bg-timed-out text-[#111113]" : "bg-raised text-fg-muted")}>{count}</span>
      </button>
    </div>
  );
}

export function ControlRoomView() {
  const [params, setParams] = useUrlState();
  const needs = params.get("show") === "attention";
  const agents = useAgents({ limit: 200 }, LIVE);
  const running = useExecutions({ status: ["running"], limit: RUNS_SHOWN }, LIVE);
  const open = useAnomalies({ status: ["open"], limit: 200 }, LIVE);
  const runs = running.data?.items ?? [];
  const controls = useRunningControls(runs.map((run) => run.id));
  const anomaliesOf = (id: ID) => (open.data?.items ?? []).filter((anomaly) => anomaly.execution_id === id);
  const flagged = runs.filter((run) => needsAttention(controls.get(run.id), anomaliesOf(run.id)));
  const shown = needs ? flagged : runs;
  const total = running.data?.total ?? 0;

  // Agents with a run on screen first, then by name. Attention doesn't move a card, so nothing jumps while it is read.
  const live = new Set(runs.map((run) => run.agent_id));
  const cards = [...(agents.data?.items ?? [])]
    .filter((agent) => !needs || flagged.some((run) => run.agent_id === agent.id))
    .sort((a, b) => Number(live.has(b.id)) - Number(live.has(a.id)) || a.name.localeCompare(b.name));
  const error = agents.error ?? running.error;

  return (
    <Page
      title="Control room"
      description="Every agent, the runs it has going, and what needs somebody."
      actions={agents.data && running.data && <Filter needs={needs} count={flagged.length} onChange={(next) => setParams({ show: next ? "attention" : null })} />}
    >
      {error ? (
        <ErrorState error={error} onRetry={() => void Promise.all([agents.refetch(), running.refetch()])} title="The control room could not be loaded" />
      ) : !agents.data || !running.data ? (
        <div role="group" aria-busy="true" aria-label="Loading the agents" className="flex flex-col gap-3">
          {Array.from({ length: 3 }, (_, index) => (
            <Skeleton key={index} className="h-28 w-full rounded-xl" />
          ))}
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          {open.error !== null && (
            <p role="status" className="text-xs text-timed-out">
              The open anomalies could not be loaded, so a run may need attention without it being said here. Trying again.
            </p>
          )}
          {total > runs.length && (
            <p className="text-xs text-fg-muted">
              The newest {runs.length} of {formatCount(total)} runs that are going.{" "}
              <Link href="/executions?status=running" className="rounded-sm text-fg underline underline-offset-2">
                See all of them
              </Link>
            </p>
          )}
          {cards.map((agent) => {
            const own = shown.filter((run) => run.agent_id === agent.id);
            const going = agent.stats.running;
            return (
              <section key={agent.id} aria-label={agent.name} className="overflow-hidden rounded-xl border border-line-subtle bg-surface">
                <header className="flex flex-wrap items-baseline gap-x-3 px-4 py-2.5">
                  <h2 className="min-w-0 text-sm font-semibold wrap-anywhere">
                    <Link href={`/agents/${agent.id}`} className="rounded-sm underline-offset-4 hover:underline">
                      {agent.name}
                    </Link>
                  </h2>
                  {own.length > 0 && <span className="text-xs text-fg-subtle">{pluralize(own.length, "live run")}</span>}
                </header>
                {own.length > 0 ? (
                  <ul>
                    {own.map((run) => (
                      <RunRow key={run.id} run={run} watched={controls.get(run.id)} anomalies={anomaliesOf(run.id)} />
                    ))}
                  </ul>
                ) : going > 0 ? (
                  <p className="border-t border-line-subtle px-4 py-3 text-fg-muted">
                    <Link href={`/executions?agent_id=${agent.id}&status=running`} className="rounded-sm underline underline-offset-2">
                      {pluralize(going, "live run")}
                    </Link>
                  </p>
                ) : (
                  <LastRun agent={agent} />
                )}
              </section>
            );
          })}
          {cards.length === 0 &&
            (needs ? (
              <EmptyState icon={Blocks} title="Nothing needs attention" description="No live run is held by a pause, has gone silent or has an open anomaly." />
            ) : (
              <EmptyState
                icon={Blocks}
                title="No agents yet"
                description="An agent appears here the first time it runs with the Ghostwatch SDK."
                action={
                  <Button asChild variant="outline" size="sm">
                    <Link href="/connect">Connect an agent</Link>
                  </Button>
                }
              />
            ))}
        </div>
      )}
    </Page>
  );
}
