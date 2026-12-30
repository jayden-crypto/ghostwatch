import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api/errors";
import type { Investigation, StoredEvent, Trace } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

// The run of the late-events sample: fetch_tickets ended late, summarize started late, no end reported.
const sample = fixtures["executions.trace.exe_0000000000000000000000000000004e"];
const log = fixtures["executions.events.exe_0000000000000000000000000000004e"].items;
const id = sample.execution.id;
const endedAt = Date.parse(sample.execution.ended_at!);
const report = fixtures["investigations.get.timeout"];

/** The backend's state; tests change it as a slow agent would. */
const world: { trace: Trace; events: StoredEvent[]; investigation: Investigation; eventsFail: boolean } = {
  trace: sample,
  events: log,
  investigation: report,
  eventsFail: false,
};
const calls = { trace: 0, investigation: 0, events: [] as { limit?: number; offset?: number }[] };
vi.mock("@/lib/api/client", () => ({
  api: {
    getTrace: async () => ((calls.trace += 1), structuredClone(world.trace)),
    getInvestigation: async () => ((calls.investigation += 1), structuredClone(world.investigation)),
    getControl: async () => {
      throw new Error("not controllable");
    },
    listEvents: async (_id: string, params: { limit: number; offset: number }) => {
      calls.events.push(params);
      if (world.eventsFail) throw new ApiError("internal_error", "The log is down.", 500);
      return { items: world.events.slice(params.offset, params.offset + params.limit), total: world.events.length, ...params };
    },
  },
}));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(window.location.search) }));

const { TraceView } = await import("@/components/trace/trace-view");
const { InvestigationView } = await import("@/components/investigation/investigation-view");

/** The world after the first `count` events of the log, with `more` events after them. */
const receive = (count: number, more: StoredEvent[] = []) => {
  world.events = [...log.slice(0, count), ...more];
  world.trace = { ...sample, event_count: world.events.length };
};
const agentEnd: StoredEvent = { ...log[5], id: "evt_end", seq: 7, type: "execution.completed", payload: {} };

const open = async (ui = <TraceView executionId={id} />) => {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
  );
  await pass(50);
};
const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const note = () => screen.getByTestId("late-report");

beforeEach(() => {
  vi.useFakeTimers({ now: endedAt + 60_000 });
  receive(6);
  Object.assign(world, { investigation: report, eventsFail: false });
  Object.assign(calls, { trace: 0, investigation: 0, events: [] });
  window.history.replaceState(null, "", "/");
});
afterEach(() => vi.useRealTimers());

describe("a run that Ghostwatch timed out", () => {
  it("says what arrived later, and that the run's totals leave it out", async () => {
    await open();
    expect(note()).toHaveTextContent("Ghostwatch timed this run out, then received 2 more events from the agent. The agent has not reported an end.");
    expect(note()).toHaveTextContent("status, duration, tokens and cost are those at the timeout, without what came later");
    expect(note()).not.toHaveTextContent("investigated once more");
  });

  it("marks the late step in the inspector, and not the one that was on time", async () => {
    window.history.replaceState(null, "", `/?step=${sample.steps[1].id}`);
    await open();
    expect(within(screen.getByTestId("step-inspector")).getByText(/this step's end reached Ghostwatch after it had timed the run out/)).toBeInTheDocument();
  });

  it("follows the agent while the page is open, then stops, and fetches the second investigation", async () => {
    window.history.replaceState(null, "", "/?tab=investigation");
    receive(4);
    await open();
    expect(note()).toHaveTextContent("Nothing from the agent has arrived since. This page looks for more every 5 seconds.");
    expect(calls.investigation).toBe(1);

    receive(6);
    await pass(5_100);
    expect(note()).toHaveTextContent("received 2 more events");

    receive(6, [agentEnd]);
    world.investigation = { ...report, id: "inv_second", status: "queued", completed_at: null, report: null };
    await pass(5_100);
    expect(note()).toHaveTextContent("received 3 more events from the agent. The agent reported the run as completed.");
    expect(note()).toHaveTextContent("the run was investigated once more, so Investigations can list it twice");
    expect(screen.getByText("Queued", { selector: "p" })).toBeInTheDocument();

    await pass(6_000);
    const settled = calls.trace;
    await pass(30_000);
    expect(calls.trace).toBe(settled);
  });

  it("keeps the investigation's own page current too", async () => {
    receive(4);
    await open(<InvestigationView executionId={id} />);
    expect(calls.investigation).toBe(1);
    receive(6, [agentEnd]);
    await pass(5_100);
    expect(calls.investigation).toBe(2);
  });

  it("stops looking an hour after the timeout, and says so", async () => {
    vi.setSystemTime(endedAt + 61 * 60_000);
    await open();
    expect(note()).toHaveTextContent("This page has stopped looking for more. Reload it to look again.");
    await pass(6_000); // once more, because the first answer came before the log was read
    const before = calls.trace;
    expect(before).toBeLessThanOrEqual(2);
    await pass(30_000);
    expect(calls.trace).toBe(before);
  });

  it("follows an agent whose clock is two hours behind, from the first read of the log on", async () => {
    const wrong = new Date(endedAt - 2 * 3_600_000).toISOString();
    const by = (events: StoredEvent[]) => events.map((event) => (event.type === "execution.timed_out" ? { ...event, timestamp: wrong } : event));
    const receiveBy = (count: number) => {
      receive(count);
      world.events = by(world.events);
      world.trace = { ...world.trace, execution: { ...world.trace.execution, ended_at: wrong } };
    };
    receiveBy(4);
    await open();
    expect(note()).toHaveTextContent("Nothing from the agent has arrived since. This page looks for more every 5 seconds.");
    receiveBy(5);
    await pass(5_100);
    expect(note()).toHaveTextContent("received 1 more event ");
    receiveBy(6);
    await pass(5_100);
    expect(note()).toHaveTextContent("received 2 more events");
  });

  it("says it isn't known what was late when the log can't be read, and can try again", async () => {
    world.eventsFail = true;
    await open();
    expect(screen.queryByTestId("late-report")).not.toBeInTheDocument();
    const alert = screen.getByText(/Not known whether any of these steps arrived after a timeout: The log is down\./);
    world.eventsFail = false;
    await act(async () => within(alert.parentElement!).getByRole("button", { name: "Retry" }).click());
    await pass(50);
    expect(note()).toHaveTextContent("received 2 more events");
  });

  it("doesn't look for more than an hour when the log can't be read either", async () => {
    world.eventsFail = true;
    vi.setSystemTime(endedAt + 61 * 60_000);
    await open();
    await pass(6_000);
    const settled = calls.trace;
    await pass(30_000);
    expect(calls.trace).toBe(settled);
  });

  it("reads the log from its end, only as far back as the timeout", async () => {
    const lines = (from: number, count: number): StoredEvent[] =>
      Array.from({ length: count }, (_, index) => ({ ...log[4], id: `evt_l${from + index}`, seq: from + index, type: "log", payload: { message: "x" } }));
    world.events = [...lines(1, 500), { ...log[3], seq: 501 }, ...lines(502, 250)];
    world.trace = { ...sample, event_count: 751 };
    await open();
    expect(note()).toHaveTextContent("received 250 more events");
    expect(calls.events).toEqual([
      { limit: 200, offset: 551 },
      { limit: 200, offset: 351 },
    ]);
  });

  it("reads no further back than a timeout that the agent reported itself", async () => {
    const lines = (from: number, count: number): StoredEvent[] =>
      Array.from({ length: count }, (_, index) => ({ ...log[4], id: `evt_l${from + index}`, seq: from + index, type: "log", payload: { message: "x" } }));
    world.events = [...lines(1, 500), { ...log[3], seq: 501, timestamp: sample.execution.ended_at!, payload: {} }];
    world.trace = { ...sample, event_count: 501 };
    await open();
    expect(screen.queryByTestId("late-report")).not.toBeInTheDocument();
    expect(calls.events).toEqual([{ limit: 200, offset: 301 }]);

    // One that it reports after Ghostwatch's timeout is not the run's end: the log is read on.
    world.events = [...lines(1, 10), { ...log[3], seq: 11 }, ...lines(12, 250), { ...agentEnd, seq: 262, type: "execution.timed_out", timestamp: "2026-12-01T00:00:00.000Z" }];
    world.trace = { ...sample, event_count: 262 };
    calls.events = [];
    cleanup();
    await open();
    expect(note()).toHaveTextContent("received 251 more events");
    expect(calls.events).toHaveLength(2);
  });

  it("shows no note for a timeout from before late events were kept, and stops asking", async () => {
    world.events = [...log.slice(0, 3), { ...log[3], payload: {} }];
    world.trace = { ...sample, event_count: 4 };
    await open();
    expect(screen.queryByTestId("late-report")).not.toBeInTheDocument();
    await pass(6_000);
    const settled = calls.trace;
    await pass(30_000);
    expect(calls.trace).toBe(settled);
  });
});

describe("anomalies on a running run", () => {
  it("are shown with the reminder that the run is still going, which goes once it has ended", async () => {
    const running = fixtures["executions.trace.exe_0000000000000000000000000000004c"];
    world.trace = running;
    await open(<TraceView executionId={running.execution.id} />);
    const strip = screen.getByRole("region", { name: "Anomalies on this execution" });
    expect(within(strip).getByText("retrieve_kb repeated 10 times with the same input")).toBeInTheDocument();
    expect(strip).toHaveTextContent("Raised while the run is still going.");
    world.trace = { ...running, execution: { ...running.execution, status: "failed", ended_at: sample.execution.ended_at, duration_ms: 1 } };
    await pass(3_100);
    expect(strip).not.toHaveTextContent("Raised while the run is still going.");
  });
});
