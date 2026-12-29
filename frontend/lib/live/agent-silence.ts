/**
 * How long a run's agent has not asked Ghostwatch for requests, from the answers of `/share/control`. Pure,
 * so it can be tested without a page.
 *
 * The SDK asks about once a second, also while the agent is held, and at most about 10 s apart while asking
 * fails (sdk/python/ghostwatch/control.py). A process that was killed can't report its own end, so this is
 * the only sign of it until the run times out.
 *
 * The time is measured on this page: from the arrival of the first answer with a given `sdk_last_poll_at` to
 * the sending of the newest request that was still answered with it. So it is never more than the truth, a
 * wrong clock can't make it up, and neither can a lost connection: without answers it doesn't grow.
 */
import type { ID, RunControl } from "@/lib/api/types";

/** How often the page asks: `sdk_last_poll_at` doesn't move `control_revision`, so no hint tells of it. */
export const SILENCE_CHECK_MS = 10_000;
/** From here on it is shown: longer than the SDK's longest gap between two tries. */
export const SILENT_AFTER_MS = 15_000;

export interface Heard {
  runId: ID;
  /** `sdk_last_poll_at`; null when the agent has never asked. */
  lastPollAt: string | null;
  /** `performance.now()` when the first answer with it arrived. */
  since: number;
  /** `performance.now()` when the newest request answered with it was sent. */
  until: number;
}

const timeOf = (pollAt: string | null) => (pollAt === null ? -Infinity : Date.parse(pollAt));

export function hear(before: Heard | null, control: RunControl, sentAt: number, receivedAt: number): Heard {
  const lastPollAt = control.sdk_last_poll_at;
  if (before === null || before.runId !== control.execution_id || timeOf(lastPollAt) > timeOf(before.lastPollAt)) {
    return { runId: control.execution_id, lastPollAt, since: receivedAt, until: receivedAt };
  }
  // An older poll time comes from an answer that was overtaken: it says nothing new.
  if (timeOf(lastPollAt) < timeOf(before.lastPollAt)) return before;
  return { ...before, until: Math.max(before.until, sentAt) };
}

export interface Silence {
  /** At least this long: rounded down to what `Duration` shows (seconds, from an hour on minutes). */
  ms: number;
  lastPollAt: string | null;
}

export function silenceOf(heard: Heard | null): Silence | null {
  if (heard === null) return null;
  const ms = heard.until - heard.since;
  if (ms < SILENT_AFTER_MS) return null;
  const shown = ms < 3_600_000 ? 1_000 : 60_000;
  return { ms: Math.floor(ms / shown) * shown, lastPollAt: heard.lastPollAt };
}
