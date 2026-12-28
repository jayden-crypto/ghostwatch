/**
 * What "Mark as expected" changes, in words. The rules are in docs/API.md, `PATCH /anomalies/{anomaly_id}`,
 * and in the backend's `services/anomaly/baseline.py`.
 */
import type { Anomaly, AnomalyType } from "@/lib/api/types";

const SPIKE = (what: string) =>
  `While this run counts for the baseline, later runs are flagged only above at least 1.5 times ${what}.`;

/** What it changes for this type of anomaly in later runs. Every type not named here is simply flagged again. */
const LATER_RUNS: Partial<Record<AnomalyType, string>> = {
  unexpected_pattern: "The tools this run used are known from then on: a later run isn't flagged for using them.",
  duration_spike: SPIKE("the time this run took"),
  token_spike: SPIKE("the tokens this run used"),
  repeated_step: "A later run that repeats a step like this is flagged again. A tool that is meant to repeat needs may_repeat=True in the agent's code.",
};

export function expectedEffects({ type, severity }: Pick<Anomaly, "type" | "severity">): string[] {
  return [
    LATER_RUNS[type] ?? "A later run with the same problem is flagged again.",
    severity === "low"
      ? "A low anomaly doesn't keep a run out of the agent's baseline, so nothing changes there."
      : "This anomaly no longer keeps the run out of the agent's baseline. The run counts if it completed, isn't a replay, nobody paused or instructed it, and every other anomaly of medium severity or above on it is expected too.",
    "Reopen takes all of this back.",
  ];
}
