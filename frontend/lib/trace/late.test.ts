import { describe, expect, it } from "vitest";

import type { EventType, Json, StoredEvent } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

import { awaitsLateEvents, LATE_WATCH_MS, lateEventsOf } from "./late";

const RECEIVED = "2026-11-14T12:00:00.000Z";
const event = (seq: number, type: EventType, payload: { [k: string]: Json } = {}): StoredEvent => ({
  id: `evt_${seq}`,
  seq,
  type,
  // The agent's clock can be far behind the server's: nothing may be read from the time.
  timestamp: "2026-11-14T00:00:00.000Z",
  received_at: RECEIVED,
  payload,
});
const timeout = (seq: number) => event(seq, "execution.timed_out", { ended_by: "ghostwatch" });

describe("lateEventsOf", () => {
  it("tells steps that started after the timeout from steps whose end came after it", () => {
    const late = lateEventsOf([
      event(1, "step.started", { step_id: "stp_a" }),
      event(2, "step.completed", { step_id: "stp_a" }),
      event(3, "step.started", { step_id: "stp_b" }),
      timeout(4),
      event(5, "log", { message: "still here" }),
      event(6, "step.failed", { step_id: "stp_b" }),
      event(7, "step.started", { step_id: "stp_c" }),
      event(8, "step.completed", { step_id: "stp_c" }),
    ])!;
    expect(late).toMatchObject({ timeoutSeq: 4, timeoutReceivedAt: RECEIVED, count: 4, agentEnd: null });
    expect([...late.steps]).toEqual([
      ["stp_b", "ended"],
      ["stp_c", "started"],
    ]);
  });

  it("finds the agent's own end, a timeout it reports itself included", () => {
    expect(lateEventsOf([timeout(1), event(2, "execution.completed")])!.agentEnd).toBe("execution.completed");
    expect(lateEventsOf([timeout(1), event(2, "execution.timed_out")])!.agentEnd).toBe("execution.timed_out");
  });

  it("is null for a run that the agent ended, and for a timeout from before late events were kept", () => {
    expect(lateEventsOf([event(1, "execution.timed_out"), event(2, "log")])).toBeNull();
    expect(lateEventsOf(fixtures["executions.events.exe_00000000000000000000000000000068"].items)).toBeNull();
  });
});

describe("awaitsLateEvents", () => {
  const ended = Date.parse(RECEIVED);
  const run = { status: "timed_out", ended_at: RECEIVED } as const;
  const nothingYet = lateEventsOf([timeout(1)]);

  it("looks for an hour, until the agent reports an end", () => {
    expect(awaitsLateEvents(run, nothingYet, ended + 1_000)).toBe(true);
    expect(awaitsLateEvents(run, undefined, ended + LATE_WATCH_MS)).toBe(true); // the log hasn't been read yet
    expect(awaitsLateEvents(run, undefined, ended + 1_000, true)).toBe(true); // it can't be read
    expect(awaitsLateEvents(run, undefined, ended + LATE_WATCH_MS, true)).toBe(false);
    expect(awaitsLateEvents(run, nothingYet, ended + LATE_WATCH_MS)).toBe(false);
    expect(awaitsLateEvents(run, lateEventsOf([timeout(1), event(2, "execution.failed")]), ended + 1_000)).toBe(false);
  });

  it.each([-2, 2])("counts the hour from when the server stored the timeout: the agent's clock is %i hours off", (hours) => {
    const off = { ...run, ended_at: new Date(ended + hours * 3_600_000).toISOString() };
    expect(awaitsLateEvents(off, nothingYet, ended + 1_000)).toBe(true);
    expect(awaitsLateEvents(off, nothingYet, ended + LATE_WATCH_MS)).toBe(false);
  });

  it("doesn't look when nothing can arrive: Ghostwatch didn't end the run, or it didn't time out", () => {
    expect(awaitsLateEvents(run, null, ended + 1_000)).toBe(false);
    expect(awaitsLateEvents({ ...run, status: "completed" }, undefined, ended + 1_000)).toBe(false);
  });
});
