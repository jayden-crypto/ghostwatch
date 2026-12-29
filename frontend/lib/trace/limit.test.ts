import { describe, expect, it } from "vitest";

import type { Json } from "@/lib/api/types";

import { limitPassed } from "./limit";

const over = { kind: "max_value", field: "amount", limit: 189, value: 50_000, mode: "enforce", reason: "over" };
const passed = (limit: Json) => limitPassed({ metadata: { limit } });

describe("limitPassed", () => {
  it.each<[Json, string, boolean, string]>([
    [over, "This call was not run: amount is 50000, and its limit is 189.", true, "over limit"],
    [{ ...over, mode: "observe" }, "This call went over a limit that only observes: amount is 50000, and its limit is 189.", false, "over limit"],
    [{ ...over, value: "lots", reason: "unreadable" }, 'This call was not run: amount has to be a number of at most 189, and it is "lots".', true, "over limit"],
    [{ ...over, kind: "max_calls", field: null, limit: 3, value: 4 }, "This call was not run: it is call 4 of this run, and the limit is 3.", true, "over limit"],
    [
      { ...over, kind: "allowed_tools", field: null, limit: ["search"], value: "refund", reason: "not_allowed" },
      "This call was not run: it is not one of the agent's allowed tools.",
      true,
      "not allowed",
    ],
    [
      { ...over, kind: "allowed_tools", field: null, limit: ["search"], value: "refund", reason: "not_allowed", mode: "observe" },
      "This tool was called, although it is not one of the agent's allowed tools.",
      false,
      "not allowed",
    ],
  ])("says what happened: %j", (limit, sentence, stopped, tag) => {
    expect(passed(limit)).toEqual({ sentence, stopped, tag });
  });

  it("shortens a long value", () => {
    expect(passed({ ...over, value: "x".repeat(500), reason: "unreadable" })?.sentence.length).toBeLessThan(150);
  });

  // The agent's own metadata may have a `limit` of any kind.
  it.each<[Json]>([
    [null],
    [189],
    ["over"],
    [[]],
    [{}],
    [{ ...over, kind: "toString" }],
    [{ ...over, kind: "min_value" }],
    [{ ...over, mode: "warn" }],
    [{ ...over, reason: "not_allowed" }],
    [{ ...over, field: null }],
  ])("takes nothing else for a limit: %j", (limit) => {
    expect(passed(limit)).toBeNull();
  });

  it("is null for a step without one", () => {
    expect(limitPassed({ metadata: {} })).toBeNull();
  });
});
