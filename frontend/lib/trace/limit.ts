/**
 * A call that went over a limit which the agent's code declares (docs/API.md, `tool_limit`).
 *
 * The SDK writes what it found into the step's `metadata.limit`. With the mode `enforce` the call didn't run, with
 * `observe` the limit didn't stop it. The words are the same as in the backend's `services/anomaly/limits.py`.
 */
import type { Json, Step } from "@/lib/api/types";
import { isJsonObject } from "@/lib/json";

export interface LimitPassed {
  /** Whether the limit kept the call from running. */
  stopped: boolean;
  /** For the row of the step, where there is little room. */
  tag: "over limit" | "not allowed";
  /** A whole sentence. */
  sentence: string;
}

const REASONS: Record<string, readonly Json[]> = {
  max_value: ["over", "unreadable"],
  max_calls: ["over"],
  allowed_tools: ["not_allowed"],
};

const SHOWN_CHARS = 40;
const short = (text: string) => (text.length <= SHOWN_CHARS ? text : `${text.slice(0, SHOWN_CHARS)}…`);
const shown = (value: Json | undefined) => short(JSON.stringify(value ?? null));

/** An agent can write anything into its metadata, so something of another shape is no limit. */
export function limitPassed(step: Pick<Step, "metadata">): LimitPassed | null {
  const limit = step.metadata.limit;
  if (limit === undefined || !isJsonObject(limit)) return null;
  const { kind, field, mode, reason } = limit;
  if (typeof kind !== "string" || !Object.hasOwn(REASONS, kind) || !REASONS[kind].includes(reason)) return null;
  if (mode !== "observe" && mode !== "enforce") return null;

  const most = shown(limit.limit);
  const value = shown(limit.value);
  let why: string;
  if (kind === "allowed_tools") why = "it is not one of the agent's allowed tools";
  else if (kind === "max_calls") why = `it is call ${value} of this run, and the limit is ${most}`;
  else if (typeof field !== "string") return null;
  else if (reason === "over") why = `${short(field)} is ${value}, and its limit is ${most}`;
  else why = `${short(field)} has to be a number of at most ${most}, and it is ${value}`;

  const stopped = mode === "enforce";
  // Not "it ran": the SDK checks the limit first, and a pause or a replay may still have kept the call from running.
  const observed = kind === "allowed_tools" ? `This tool was called, although ${why}.` : `This call went over a limit that only observes: ${why}.`;
  return {
    stopped,
    tag: kind === "allowed_tools" ? "not allowed" : "over limit",
    sentence: stopped ? `This call was not run: ${why}.` : observed,
  };
}
