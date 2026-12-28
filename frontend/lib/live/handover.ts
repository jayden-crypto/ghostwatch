/**
 * What a shared run's page offers about who has control (docs/MULTIPLAYER_PLAN.md, section 10, A10), from
 * `/share/control` and the newest heartbeat answer. Pure, so the rules can be tested without a page.
 *
 * - Somebody with a controller link who doesn't have control can take it when nobody has it, or when the
 *   controller has been away for 30 s (the gateway's HERE_FOR_MS). Otherwise they can ask for it.
 * - "may be away" shows only once a heartbeat answer says less than MAY_BE_AWAY_MS is left. A present
 *   controller's lease is normally 20–30 s, since their page says it is there every 10 s.
 * - The lease in an answer is counted down on this page. Reaching 0 that way proves nothing (the controller
 *   may have sent a heartbeat since), so the page asks again at once, and offers to take control only when
 *   an answer itself says 0.
 * - Asking and taking are the same request: the gateway gives control if it is free or the controller is
 *   away, and otherwise records the request. So whatever this page shows, the answer decides.
 */
import type { ID, ParticipantRef, RunControl } from "@/lib/api/types";

/** Below this lease, the controller may be away. */
export const MAY_BE_AWAY_MS = 15_000;

/** A heartbeat answer's `lease_remaining_ms`, and when it arrived. */
export interface Lease {
  ms: number | null;
  receivedAt: number;
}

export type Offer =
  /** Nothing to offer: a viewer, the person with control, or a run that can't be controlled. */
  | { kind: "none" }
  /** Nobody has control, or the controller is away: take it. */
  | { kind: "take"; away: ParticipantRef | null }
  /** The controller is here (or this page doesn't know yet): ask for control. */
  | { kind: "ask"; controller: ParticipantRef; asked: boolean; mayBeAwayInMs: number | null }
  /** The lease ran out on this page's count; waiting for an answer that says so. */
  | { kind: "checking"; controller: ParticipantRef; asked: boolean };

export function offerOf({
  youId,
  role,
  control,
  lease,
  now,
}: {
  youId: ID;
  role: ParticipantRef["role"];
  control: RunControl;
  /** The newest heartbeat answer's lease, only while it is about the controller `control` names. */
  lease: Lease | null;
  now: number;
}): Offer {
  if (role !== "controller" || !control.controllable) return { kind: "none" };
  const controller = control.controller;
  if (controller === null) return { kind: "take", away: null };
  if (controller.id === youId) return { kind: "none" };
  const asked = control.control_requests.some((request) => request.participant.id === youId);
  if (lease === null || lease.ms === null) return { kind: "ask", controller, asked, mayBeAwayInMs: null };
  if (lease.ms <= 0) return { kind: "take", away: controller };
  const left = lease.ms - Math.max(0, now - lease.receivedAt);
  if (left <= 0) return { kind: "checking", controller, asked };
  return { kind: "ask", controller, asked, mayBeAwayInMs: lease.ms < MAY_BE_AWAY_MS ? left : null };
}

/** `0:12` for 11 001–12 000 ms: whole seconds, rounded up, so it never shows 0:00 before it is time. */
export function countdown(ms: number): string {
  const seconds = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/**
 * The requests the person with control is shown: not their own, and not one they answered "Not now" to,
 * until that person asks again (a newer `requested_at`). "Not now" is kept on this page only.
 */
export function shownRequests(control: RunControl, youId: ID, dismissed: ReadonlyMap<ID, string>) {
  return control.control_requests.filter(
    (request) => request.participant.id !== youId && dismissed.get(request.participant.id) !== request.requested_at,
  );
}
