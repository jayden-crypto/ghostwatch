/**
 * What an agent sent after Ghostwatch had timed its run out (docs/API.md, "late events").
 *
 * Decided by the event log alone: the timeout is an `execution.timed_out` event that says
 * `{"ended_by": "ghostwatch"}`, and whatever has a higher `seq` arrived after it. Times are never compared:
 * steps carry the agent's clock and the timeout the server's.
 */
import type { EventType, ExecutionDetail, ID, StoredEvent } from "@/lib/api/types";

export type LateStep = "started" | "ended";

export interface LateEvents {
  /** The `seq` of the timeout. */
  timeoutSeq: number;
  /** How many events came after it, log lines included. */
  count: number;
  /** Steps Ghostwatch first heard of after the timeout ("started"), or whose end came after it ("ended"). */
  steps: ReadonlyMap<ID, LateStep>;
  /** The end the agent itself reported after the timeout, or null while it has not. */
  agentEnd: EventType | null;
}

const AGENT_ENDS: readonly EventType[] = ["execution.completed", "execution.failed", "execution.timed_out"];

const isGhostwatchTimeout = (event: StoredEvent): boolean =>
  event.type === "execution.timed_out" && event.payload.ended_by === "ghostwatch";

/**
 * The timeout that ended the run, whoever reported it: the run's `ended_at` is that event's own timestamp. An end
 * that the agent reports after Ghostwatch's timeout doesn't change `ended_at`, so it isn't taken for this one.
 */
export const isTimeoutAt = (event: StoredEvent, endedAt: string | null): boolean =>
  event.type === "execution.timed_out" && event.timestamp === endedAt;

/** From events in `seq` order that reach back to the timeout, or null when Ghostwatch didn't end the run. */
export function lateEventsOf(events: StoredEvent[]): LateEvents | null {
  const index = events.findIndex(isGhostwatchTimeout);
  if (index === -1) return null;
  const late = events.slice(index + 1);
  const steps = new Map<ID, LateStep>();
  for (const event of late) {
    const stepId = event.payload.step_id;
    if (typeof stepId !== "string") continue;
    if (event.type === "step.started") steps.set(stepId, "started");
    else if ((event.type === "step.completed" || event.type === "step.failed") && !steps.has(stepId)) steps.set(stepId, "ended");
  }
  return {
    timeoutSeq: events[index].seq,
    count: late.length,
    steps,
    agentEnd: late.find((event) => AGENT_ENDS.includes(event.type))?.type ?? null,
  };
}

/** How long after a timeout an open page keeps looking for late events. An agent that died never reports an end. */
export const LATE_WATCH_MS = 60 * 60 * 1000;

/**
 * Can more still arrive, and is it worth looking? `late` is undefined while the log has not been read.
 * Null means Ghostwatch didn't end the run, so nothing but log lines is accepted.
 */
export function awaitsLateEvents(
  execution: Pick<ExecutionDetail, "status" | "ended_at">,
  late: LateEvents | null | undefined,
  now: number,
): boolean {
  if (execution.status !== "timed_out" || execution.ended_at === null) return false;
  if (late === null || late?.agentEnd) return false;
  return now - Date.parse(execution.ended_at) < LATE_WATCH_MS;
}

/** What is known about a late step. When it really happened isn't: the agent may have been slow, or cut off. */
export const LATE_STEP_HINT: Record<LateStep, string> = {
  started: "Late: Ghostwatch first heard of this step after it had timed the run out.",
  ended: "Late: this step's end reached Ghostwatch after it had timed the run out.",
};
