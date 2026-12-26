import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/errors";
import type { ShareApi, ShareStreamHandlers } from "@/lib/api/share-client";
import type { ShareSession, StreamHint, Trace } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

const SESSION: ShareSession = fixtures["share.session"];
const TRACE: Trace = fixtures["share.trace"];

const hint = (overrides: Partial<StreamHint> = {}): StreamHint => ({
  execution_id: TRACE.execution.id,
  execution_status: "running",
  last_seq: 1,
  last_intervention_ordinal: 0,
  control_revision: 0,
  control_state: "running",
  ...overrides,
});

const streams: ShareStreamHandlers[] = [];
const share = {
  trace: vi.fn<ShareApi["trace"]>(),
  hint: vi.fn<ShareApi["hint"]>(),
  session: vi.fn<ShareApi["session"]>(),
  openStream: vi.fn<ShareApi["openStream"]>(),
};
vi.mock("@/lib/api/share-client", () => ({ shareApi: share }));
const { LiveRun, REFETCH_GAP_MS } = await import("@/components/live/live-run");

function show(session: ShareSession = SESSION) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <LiveRun session={session} />
    </QueryClientProvider>,
  );
  return {
    showSession: (next: ShareSession) =>
      view.rerender(
        <QueryClientProvider client={client}>
          <LiveRun session={next} />
        </QueryClientProvider>,
      ),
  };
}

const wait = (ms: number) => act(() => new Promise((resolve) => setTimeout(resolve, ms)));

const frame = async (message: Parameters<ShareStreamHandlers["onMessage"]>[0]) => {
  await act(async () => streams.at(-1)!.onMessage(message));
};

beforeEach(() => {
  streams.length = 0;
  share.trace.mockReset().mockResolvedValue(TRACE);
  share.hint.mockReset().mockResolvedValue(hint());
  share.session.mockReset().mockResolvedValue(SESSION);
  share.openStream.mockReset().mockImplementation((handlers) => {
    streams.push(handlers);
    return { close() {} };
  });
});
afterEach(() => vi.useRealTimers());

describe("LiveRun", () => {
  it("shows the run and goes live on the first frame", async () => {
    show();
    expect(await screen.findByRole("heading", { name: TRACE.execution.agent_name })).toBeInTheDocument();
    expect(screen.getByText(/You joined as/)).toHaveTextContent(`You joined as ${SESSION.participant.display_name} (name not verified)`);
    expect(screen.getByTestId("sync-badge")).toHaveAttribute("data-mode", "connecting");
    await frame({ event: "hello", data: hint() });
    expect(screen.getByTestId("sync-badge")).toHaveAttribute("data-mode", "live");
  });

  it("refetches the trace when last_seq moves, not when only a ping repeats it", async () => {
    show();
    await screen.findByRole("heading", { name: TRACE.execution.agent_name });
    await frame({ event: "hello", data: hint() });
    const calls = share.trace.mock.calls.length;
    await frame({ event: "ping", data: hint() });
    await act(() => new Promise((resolve) => setTimeout(resolve, REFETCH_GAP_MS + 50)));
    expect(share.trace).toHaveBeenCalledTimes(calls);
    await frame({ event: "changed", data: hint({ last_seq: 2 }) });
    await act(() => new Promise((resolve) => setTimeout(resolve, REFETCH_GAP_MS + 50)));
    expect(share.trace).toHaveBeenCalledTimes(calls + 1);
  });

  it("refetches and reopens the stream when the page becomes visible again", async () => {
    show();
    await screen.findByRole("heading", { name: TRACE.execution.agent_name });
    const traces = share.trace.mock.calls.length;
    const opened = share.openStream.mock.calls.length;
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    expect(share.openStream).toHaveBeenCalledTimes(opened + 1);
    expect(share.hint).toHaveBeenCalled();
    await vi.waitFor(() => expect(share.trace.mock.calls.length).toBeGreaterThan(traces));
  });

  it("keeps refetching after the run ends until the trace it shows has ended too", async () => {
    show();
    await screen.findByRole("heading", { name: TRACE.execution.agent_name });
    await frame({ event: "hello", data: hint() });
    await act(() => new Promise((resolve) => setTimeout(resolve, REFETCH_GAP_MS + 50)));
    const finished: Trace = { ...TRACE, execution: { ...TRACE.execution, status: "completed", ended_at: TRACE.execution.started_at, duration_ms: 1200 } };
    share.trace.mockRejectedValueOnce(new ApiError("network_error", "timed out")).mockResolvedValue(finished);
    await frame({ event: "end", data: hint({ execution_status: "completed", last_seq: 9 }) });
    expect(screen.getByTestId("sync-badge")).toHaveAttribute("data-mode", "ended");
    await vi.waitFor(() => expect(screen.getByRole("region", { name: "The shared run" })).toHaveTextContent("Completed"), { timeout: 8_000 });
  });

  it("lets a slow refetch land while hints keep coming, then catches up", async () => {
    let served = 0;
    share.trace.mockImplementation(
      () =>
        new Promise((resolve) => {
          const steps = ++served;
          setTimeout(() => resolve({ ...TRACE, execution: { ...TRACE.execution, step_count: steps } }), 1_500);
        }),
    );
    show();
    expect(await screen.findByText(/1 step$/, {}, { timeout: 3_000 })).toBeInTheDocument();
    // A new last_seq every 1.1 s, faster than a refetch takes: cancelling each one for the next would land none.
    await frame({ event: "hello", data: hint({ last_seq: 2 }) });
    for (let seq = 3; seq <= 5; seq++) {
      await wait(REFETCH_GAP_MS + 100);
      await frame({ event: "changed", data: hint({ last_seq: seq }) });
    }
    expect(screen.queryByText(/· 1 step$/)).not.toBeInTheDocument();
    // Once the hints stop, the view catches up with the last one.
    await vi.waitFor(() => expect(share.trace.mock.calls.length).toBeGreaterThanOrEqual(4), { timeout: 6_000 });
    const last = share.trace.mock.calls.length;
    await vi.waitFor(() => expect(screen.getByText(new RegExp(`${last} steps$`))).toBeInTheDocument(), { timeout: 4_000 });
    await wait(REFETCH_GAP_MS + 1_700);
    expect(share.trace).toHaveBeenCalledTimes(last);
  }, 20_000);

  it("never shows the previous run under a new seat", async () => {
    const { showSession } = show();
    expect(await screen.findByRole("heading", { name: TRACE.execution.agent_name })).toBeInTheDocument();
    share.trace.mockImplementation(() => new Promise(() => {}));
    showSession({ ...SESSION, execution_id: "exe_other", participant: { ...SESSION.participant, id: "ptc_other" } });
    expect(await screen.findByLabelText("Loading the run")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: TRACE.execution.agent_name })).not.toBeInTheDocument();
  });

  it("says the link has ended when the stream is revoked", async () => {
    show();
    await screen.findByRole("heading", { name: TRACE.execution.agent_name });
    await frame({ event: "revoked", data: {} });
    expect(screen.getByTestId("sync-badge")).toHaveAttribute("data-mode", "revoked");
    expect(screen.getByRole("status")).toHaveTextContent("This link was revoked or has expired");
  });

  it("says the link has ended when the trace answers 401", async () => {
    share.trace.mockRejectedValue(new ApiError("unauthorized", "gone", 401));
    show();
    expect(await screen.findByRole("status")).toHaveTextContent("This link was revoked or has expired");
  });
});
