import { describe, expect, it } from "vitest";

import type { RunControl } from "@/lib/api/types";
import { countdown, MAY_BE_AWAY_MS, offerOf, shownRequests } from "@/lib/live/handover";
import { fixtures } from "@/mocks/fixtures";

const CONTROL: RunControl = fixtures["control.get"];
const DANA = CONTROL.controller!;
const KIM = { ...DANA, id: "ptc_00000000000000000000000000000009", display_name: "Kim" };
const NOW = 1_000_000;
const offer = (control: RunControl, lease: { ms: number | null; receivedAt: number } | null, youId = KIM.id, role = KIM.role) =>
  offerOf({ youId, role, control, lease, now: NOW });

describe("offerOf", () => {
  it("offers nothing to a viewer, to the controller, or on a run that can't be controlled", () => {
    expect(offer(CONTROL, null, KIM.id, "viewer").kind).toBe("none");
    expect(offer(CONTROL, null, DANA.id).kind).toBe("none");
    expect(offer(fixtures["control.get.not_controllable"], null).kind).toBe("none");
  });

  it("offers to take control when nobody has it", () => {
    expect(offer({ ...CONTROL, controller: null }, null)).toEqual({ kind: "take", away: null });
  });

  it("offers to ask while the controller is here, or nothing is known yet", () => {
    expect(offer(CONTROL, null)).toEqual({ kind: "ask", controller: DANA, asked: false, mayBeAwayInMs: null });
    expect(offer(CONTROL, { ms: 25_000, receivedAt: NOW - 5_000 })).toMatchObject({ kind: "ask", mayBeAwayInMs: null });
  });

  it("says the controller may be away only once an answer says under MAY_BE_AWAY_MS, counted down", () => {
    expect(offer(CONTROL, { ms: MAY_BE_AWAY_MS, receivedAt: NOW - 3_000 })).toMatchObject({ mayBeAwayInMs: null });
    expect(offer(CONTROL, { ms: MAY_BE_AWAY_MS - 1, receivedAt: NOW - 3_000 })).toMatchObject({ mayBeAwayInMs: MAY_BE_AWAY_MS - 3_001 });
  });

  it("checks again when the count reaches 0, and offers to take only when an answer says 0", () => {
    expect(offer(CONTROL, { ms: 4_000, receivedAt: NOW - 4_000 })).toEqual({ kind: "checking", controller: DANA, asked: false });
    expect(offer(CONTROL, { ms: 0, receivedAt: NOW })).toEqual({ kind: "take", away: DANA });
  });

  it("knows who already asked", () => {
    const control = { ...CONTROL, control_requests: [{ participant: KIM, requested_at: "2026-11-15T17:00:00.000Z" }] };
    expect(offer(control, null)).toMatchObject({ kind: "ask", asked: true });
    expect(offer(control, { ms: 0, receivedAt: NOW })).toEqual({ kind: "take", away: DANA });
  });
});

describe("countdown", () => {
  it("rounds up to whole seconds", () => {
    expect(countdown(12_000)).toBe("0:12");
    expect(countdown(11_001)).toBe("0:12");
    expect(countdown(61_000)).toBe("1:01");
    expect(countdown(-5)).toBe("0:00");
  });
});

describe("shownRequests", () => {
  const sam = { ...KIM, id: "ptc_00000000000000000000000000000010", display_name: "Sam" };
  const control = {
    ...CONTROL,
    control_requests: [
      { participant: KIM, requested_at: "2026-11-15T17:00:00.000Z" },
      { participant: sam, requested_at: "2026-11-15T17:00:01.000Z" },
    ],
  };

  it("leaves out your own request and those answered Not now, until they ask again", () => {
    expect(shownRequests(control, sam.id, new Map()).map((request) => request.participant.id)).toEqual([KIM.id]);
    expect(shownRequests(control, DANA.id, new Map([[KIM.id, "2026-11-15T17:00:00.000Z"]])).map((r) => r.participant.id)).toEqual([sam.id]);
    expect(shownRequests(control, DANA.id, new Map([[KIM.id, "2026-11-15T16:00:00.000Z"]]))).toHaveLength(2);
  });
});
