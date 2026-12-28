import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/errors";
import type { ShareApi, ShareStreamHandlers } from "@/lib/api/share-client";
import type { Presence, RunControl, ShareSession, StreamHint, Trace } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

const SESSION: ShareSession = fixtures["share.session"];
const TRACE: Trace = fixtures["share.trace"];
const CONTROL: RunControl = { ...fixtures["control.get"], state: "running", controller: SESSION.participant };
const SAM = { ...SESSION.participant, id: "ptc_00000000000000000000000000000009", display_name: "Sam", role: "viewer" as const };
const HERE: Presence = { execution_id: TRACE.execution.id, people: [SESSION.participant, SAM], lease_remaining_ms: 30_000 };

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
  heartbeat: vi.fn<ShareApi["heartbeat"]>(),
  session: vi.fn<ShareApi["session"]>(),
  openStream: vi.fn<ShareApi["openStream"]>(),
  control: vi.fn<ShareApi["control"]>(),
  interventions: vi.fn<ShareApi["interventions"]>(),
  createIntervention: vi.fn<ShareApi["createIntervention"]>(),
  controlChanges: vi.fn<ShareApi["controlChanges"]>(),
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
  share.heartbeat.mockReset().mockResolvedValue(HERE);
  share.session.mockReset().mockResolvedValue(SESSION);
  share.control.mockReset().mockResolvedValue(CONTROL);
  share.interventions.mockReset().mockResolvedValue(fixtures["share.interventions"]);
  share.createIntervention.mockReset();
  share.controlChanges.mockReset().mockResolvedValue(fixtures["share.control_changes"]);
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

  it("refetches control and interventions when control_revision moves, not when only events do", async () => {
    show();
    await screen.findByRole("region", { name: "Run control" });
    await frame({ event: "hello", data: hint() });
    await wait(REFETCH_GAP_MS + 50);
    const controls = share.control.mock.calls.length;
    const interventions = share.interventions.mock.calls.length;
    await frame({ event: "changed", data: hint({ last_seq: 2 }) });
    await wait(REFETCH_GAP_MS + 50);
    expect(share.control).toHaveBeenCalledTimes(controls);
    expect(share.interventions).toHaveBeenCalledTimes(interventions);
    share.control.mockResolvedValue({ ...CONTROL, state: "pause_requested" });
    await frame({ event: "changed", data: hint({ last_seq: 2, control_revision: 1, control_state: "pause_requested" }) });
    await wait(REFETCH_GAP_MS + 50);
    expect(share.control).toHaveBeenCalledTimes(controls + 1);
    expect(share.interventions).toHaveBeenCalledTimes(interventions + 1);
    expect(within(screen.getByRole("region", { name: "Run control" })).getByText("Pause requested")).toBeInTheDocument();
  });

  it("shows a paused run as paused in the header, not just running", async () => {
    share.control.mockResolvedValue({ ...fixtures["control.get.paused"], execution_id: TRACE.execution.id, controller: SESSION.participant });
    show();
    const run = await screen.findByRole("region", { name: "The shared run" });
    await vi.waitFor(() => expect(within(run).getByText("Paused")).toBeInTheDocument());
    expect(within(run).getByText("Running")).toBeInTheDocument();
  });

  it("says who is here from its heartbeat, and sends one again when the page becomes visible", async () => {
    show();
    await screen.findByRole("heading", { name: TRACE.execution.agent_name });
    expect(await screen.findByTestId("people-here")).toHaveTextContent("Here now (names not verified): you (have control) · Sam");
    const sent = share.heartbeat.mock.calls.length;
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    expect(share.heartbeat).toHaveBeenCalledTimes(sent + 1);
  });

  it("shows no list from before the page was hidden until the new heartbeat answers", async () => {
    show();
    await screen.findByTestId("people-here");
    let answer!: (presence: Presence) => void;
    share.heartbeat.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    expect(screen.queryByTestId("people-here")).toBeNull();
    await act(async () => answer({ ...HERE, people: [SAM] }));
    expect(screen.getByTestId("people-here")).toHaveTextContent("Here now (names not verified): Sam");
  });

  it("says when it could not check who is here, instead of showing an old list", async () => {
    show();
    await screen.findByTestId("people-here");
    share.heartbeat.mockRejectedValue(new ApiError("network_error", "timed out"));
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    expect(await screen.findByText("Could not check who is here. Trying again.")).toBeInTheDocument();
    expect(screen.queryByTestId("people-here")).toBeNull();
  });

  it("says the link has ended when a heartbeat answers 401", async () => {
    share.heartbeat.mockRejectedValue(new ApiError("unauthorized", "gone", 401));
    show();
    expect(await screen.findByRole("status")).toHaveTextContent("This link was revoked or has expired");
    expect(screen.getByTestId("sync-badge")).toHaveAttribute("data-mode", "revoked");
  });

  it("no longer says who has control once the run has ended", async () => {
    show();
    await screen.findByTestId("people-here");
    await frame({ event: "end", data: hint({ execution_status: "completed", last_seq: 9 }) });
    expect(screen.getByTestId("people-here")).toHaveTextContent("Here now (names not verified): you · Sam");
  });

  it("keeps refetching control after the run ends until it lands", async () => {
    show();
    await screen.findByRole("region", { name: "Run control" });
    await frame({ event: "hello", data: hint() });
    await wait(REFETCH_GAP_MS + 50);
    share.control.mockRejectedValueOnce(new ApiError("network_error", "timed out")).mockResolvedValue({ ...CONTROL, paused_ms: 3_000 });
    await frame({ event: "end", data: hint({ execution_status: "completed", last_seq: 9, control_revision: 5 }) });
    await vi.waitFor(() => expect(screen.getByRole("region", { name: "Run control" })).toHaveTextContent(/paused for 3\.0 ?s in all/), {
      timeout: 8_000,
    });
  }, 12_000);
});
describe("LiveRun, who has control", () => {
  const KIM = { ...SESSION.participant, id: "ptc_00000000000000000000000000000011", display_name: "Kim" };
  const UNDER_KIM: RunControl = { ...CONTROL, controller: KIM };
  const region = () => screen.getByRole("region", { name: "Run control" });

  it("doesn't use a heartbeat answer from before the controller it shows", async () => {
    let giveControl!: (control: RunControl) => void;
    share.control.mockImplementation(() => new Promise((resolve) => (giveControl = resolve)));
    // The first answer comes while nobody is known to have control; the next one never comes.
    share.heartbeat.mockResolvedValueOnce({ ...HERE, lease_remaining_ms: 0 }).mockImplementation(() => new Promise(() => {}));
    show();
    await screen.findByTestId("people-here");
    await act(async () => giveControl(UNDER_KIM));
    expect(await screen.findByRole("button", { name: "Ask for control" })).toBeVisible();
    expect(region()).not.toHaveTextContent(/away/);
    expect(screen.queryByRole("button", { name: "Take control" })).toBeNull();
    expect(share.heartbeat).toHaveBeenCalledTimes(2); // asked again once Kim was known
  });

  it("asks once more when the count reaches 0, and offers to take only after that answer says 0", async () => {
    share.control.mockResolvedValue(UNDER_KIM);
    let left = 1_000;
    share.heartbeat.mockImplementation(async () => ({ ...HERE, lease_remaining_ms: left }));
    show();
    await vi.waitFor(() => expect(region()).toHaveTextContent("Kim (name not verified) may be away. You can take control in 0:01."));
    const before = share.heartbeat.mock.calls.length;
    left = 0;
    expect(await screen.findByRole("button", { name: "Take control" }, { timeout: 3_000 })).toBeVisible();
    expect(region()).toHaveTextContent("Kim (name not verified) is away. You can take control.");
    expect(share.heartbeat.mock.calls.length).toBe(before + 1);
  });
});

