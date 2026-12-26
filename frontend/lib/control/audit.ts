/**
 * The audit timeline of a controllable run (contract §14, "Intervention rows"): who asked for what, when,
 * and which event in the run's log confirmed it.
 *
 * Only an event confirms. A row counts as confirmed when it has `confirmed_by_seq`, never because of its
 * `status` or `confirmed_at` alone, so the timeline can always point at the event. An instruction was
 * read only when it has `read_by_seq`.
 */
import type { Intervention, Timestamp } from "@/lib/api/types";

export type AuditOutcome =
  | { kind: "confirmed"; seq: number; at: Timestamp | null; what: string }
  | { kind: "unconfirmed"; why: string };

export type AuditRead = { kind: "read"; seq: number; at: Timestamp | null } | { kind: "unread"; why: string };

export interface AuditEntry {
  outcome: AuditOutcome;
  /** For instructions only. */
  read: AuditRead | null;
}

/** What the confirming event says happened. */
const CONFIRMED: Record<Intervention["action"], string> = {
  pause: "The agent held at a checkpoint",
  resume: "The agent carried on",
  instruct: "The agent received it",
};

function unconfirmed(row: Intervention): string {
  switch (row.status) {
    case "sent":
      return "Not confirmed yet: the agent hasn't fetched it.";
    case "delivered":
      return "Not confirmed yet: the agent fetched it but hasn't reported it.";
    case "cancelled":
      return "Not confirmed: a resume replaced this pause before it took effect.";
    case "not_applied":
      return row.delivered_at
        ? "Not confirmed: the run ended after the agent fetched it, before it reported it."
        : "Not confirmed: the run ended before the agent fetched it.";
    case "confirmed":
      // The contract sets confirmed_by_seq together with the status; without it there is no event to show.
      return "Not confirmed: no confirming event is recorded for it.";
  }
}

/**
 * `ended`: the run has ended, so an unread instruction will never be read. The status alone can't say
 * that, since a confirmed row stays confirmed.
 */
export function auditOf(row: Intervention, ended: boolean): AuditEntry {
  const outcome: AuditOutcome =
    row.confirmed_by_seq !== null
      ? { kind: "confirmed", seq: row.confirmed_by_seq, at: row.confirmed_at, what: CONFIRMED[row.action] }
      : { kind: "unconfirmed", why: unconfirmed(row) };
  if (row.action !== "instruct") return { outcome, read: null };
  const read: AuditRead =
    row.read_by_seq !== null
      ? { kind: "read", seq: row.read_by_seq, at: row.read_at }
      : { kind: "unread", why: ended ? "Never read: the run ended first." : "Not read yet: the agent reads instructions at its next checkpoint." };
  return { outcome, read };
}
