import { describe, expect, it } from "vitest";

import type { Intervention } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

import { auditOf } from "./audit";

const ROWS: Intervention[] = fixtures["interventions.list.finished"].items;
const byOrdinal = (ordinal: number) => ROWS.find((row) => row.ordinal === ordinal)!;
const unconfirmedRow = (row: Intervention, status: Intervention["status"]): Intervention => ({
  ...row,
  status,
  confirmed_at: null,
  confirmed_by_seq: null,
  read_at: null,
  read_by_seq: null,
});

describe("auditOf", () => {
  it("points a confirmed row at the event that confirmed it", () => {
    expect(auditOf(byOrdinal(3), true).outcome).toMatchObject({ kind: "confirmed", seq: 12 });
    expect(auditOf(byOrdinal(3), true).read).toBeNull();
  });

  it("never shows a row as confirmed without a confirming event, whatever its status says", () => {
    const pause = byOrdinal(3);
    for (const status of ["sent", "delivered", "cancelled", "not_applied", "confirmed"] as const) {
      const outcome = auditOf(unconfirmedRow(pause, status), false).outcome;
      expect(outcome.kind, status).toBe("unconfirmed");
    }
  });

  it("says why a row is not confirmed", () => {
    const pause = byOrdinal(3);
    const why = (row: Intervention) => {
      const outcome = auditOf(row, false).outcome;
      return outcome.kind === "unconfirmed" ? outcome.why : "";
    };
    expect(why(unconfirmedRow(pause, "sent"))).toMatch(/hasn't fetched it/);
    expect(why(unconfirmedRow(pause, "delivered"))).toMatch(/fetched it but hasn't reported it/);
    expect(why(byOrdinal(1))).toMatch(/a resume replaced this pause/);
    expect(why(byOrdinal(6))).toMatch(/ended before the agent fetched it/);
    expect(why({ ...byOrdinal(6), delivered_at: byOrdinal(6).created_at })).toMatch(/ended after the agent fetched it/);
  });

  it("shows an instruction as read only with the event that read it", () => {
    expect(auditOf(byOrdinal(4), true).read).toMatchObject({ kind: "read", seq: 22 });
    const unread = { ...byOrdinal(4), read_at: byOrdinal(4).confirmed_at, read_by_seq: null };
    expect(auditOf(unread, false).read).toMatchObject({ kind: "unread", why: expect.stringMatching(/Not read yet/) });
    expect(auditOf(unread, true).read).toMatchObject({ kind: "unread", why: expect.stringMatching(/Never read/) });
  });
});
