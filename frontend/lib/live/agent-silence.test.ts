import { describe, expect, it } from "vitest";

import type { RunControl } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

import { hear, silenceOf, SILENT_AFTER_MS, type Heard } from "./agent-silence";

const answer = (lastPollAt: string | null, runId = "exe_1"): RunControl => ({
  ...fixtures["control.get"],
  execution_id: runId,
  sdk_last_poll_at: lastPollAt,
});
const P1 = "2026-12-28T12:00:01.000Z";
const P2 = "2026-12-28T12:00:02.000Z";

/** Feeds `[poll time, sent, received]` in order. */
const after = (...answers: [string | null, number, number][]) =>
  answers.reduce<Heard | null>((heard, [at, sent, received]) => hear(heard, answer(at), sent, received), null);

describe("agent silence", () => {
  it("counts from the first answer's arrival to the newest request's sending", () => {
    expect(silenceOf(after([P1, 0, 1_000], [P1, 21_500, 36_000]))).toEqual({ ms: 20_000, lastPollAt: P1 });
  });

  it("says nothing below the limit, or after one answer that took long", () => {
    expect(silenceOf(null)).toBeNull();
    expect(silenceOf(after([P1, 0, 60_000]))).toBeNull();
    expect(silenceOf(after([P1, 0, 0], [P1, SILENT_AFTER_MS - 1, SILENT_AFTER_MS]))).toBeNull();
    expect(silenceOf(after([P1, 0, 0], [P1, SILENT_AFTER_MS, SILENT_AFTER_MS]))).not.toBeNull();
  });

  it("starts again when the agent asks, and ignores an answer that was overtaken", () => {
    const heard = after([P1, 0, 0], [P1, 20_000, 20_000], [P2, 30_000, 30_000]);
    expect(silenceOf(heard)).toBeNull();
    expect(hear(heard, answer(P1), 29_000, 31_000)).toBe(heard);
  });

  it("counts for an agent that has never asked, until it does", () => {
    const heard = after([null, 0, 0], [null, 20_000, 20_000]);
    expect(silenceOf(heard)).toEqual({ ms: 20_000, lastPollAt: null });
    expect(silenceOf(hear(heard, answer(P1), 30_000, 30_000))).toBeNull();
  });

  it("starts again for another run", () => {
    const heard = hear(after([P1, 0, 0], [P1, 20_000, 20_000]), answer(P1, "exe_2"), 30_000, 30_000);
    expect(silenceOf(heard)).toBeNull();
  });

  it("rounds down to whole minutes from an hour on, so that the shown time is never too long", () => {
    expect(silenceOf(after([P1, 0, 0], [P1, 3_700_000, 3_700_000]))?.ms).toBe(3_660_000);
  });
});
