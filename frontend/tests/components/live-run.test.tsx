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
  requestControl: vi.fn<ShareApi["requestControl"]>(),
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
  share.requestControl.mockReset();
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
    let before = 0; // refetches asked for before the last hint
    for (let seq = 3; seq <= 5; seq++) {
      await wait(REFETCH_GAP_MS + 100);
      before = share.trace.mock.calls.length;
      await frame({ event: "changed", data: hint({ last_seq: seq }) });
    }
    expect(screen.queryByText(/· 1 step$/)).not.toBeInTheDocument();
    // Once the hints stop, the view catches up with the last one: exactly one more refetch, however many there were
    // before. A fixed number failed when the computer was busy and the last hint came late (2026-12-30).
    const last = before + 1;
    await vi.waitFor(() => expect(share.trace).toHaveBeenCalledTimes(last), { timeout: 6_000 });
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

  it("shows the step a pause holds back after the others, and only while it is held and not in the list", async () => {
    const paused: RunControl = { ...fixtures["control.get.paused"], execution_id: TRACE.execution.id, controller: SESSION.participant };
    const held = paused.held_before!.name;
    const step = { ...TRACE.steps[0], name: held, status: "running" as const, ended_at: null, duration_ms: null };
    share.trace.mockResolvedValue({ ...TRACE, steps: TRACE.steps.filter((one) => one.name !== held) });
    share.control.mockResolvedValue(paused);
    show();
    await vi.waitFor(() => expect(screen.getByTestId("held-step")).toHaveTextContent(`${held}Not startedHeld`));
    await frame({ event: "hello", data: hint() });
    // It has started after all: the list says so, and nothing says that it hasn't.
    share.trace.mockResolvedValue({ ...TRACE, steps: [step] });
    await frame({ event: "changed", data: hint({ last_seq: 5 }) });
    await vi.waitFor(() => expect(screen.queryByTestId("held-step")).toBeNull(), { timeout: 4_000 });
  });

  it("shows cards only for a run whose agent names its steps, and the same steps on the timeline", async () => {
    const [first, ...rest] = TRACE.steps;
    share.trace.mockResolvedValue({ ...TRACE, steps: [{ ...first, metadata: { title: "Desk lamp", summary: "Paid" } }, ...rest] });
    show();
    expect(await screen.findByTestId("step-cards")).toBeInTheDocument();
    expect(screen.queryByTestId("waterfall")).toBeNull();
    act(() => screen.getByRole("button", { name: "Timeline" }).click());
    expect(screen.getByTestId("waterfall")).toBeInTheDocument();
    expect(screen.queryByTestId("step-cards")).toBeNull();
  });

  it("keeps the timeline, without a switch, for every other run", async () => {
    show();
    expect(await screen.findByTestId("waterfall")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cards" })).toBeNull();
  });

  it("keeps the newest step in view, the last ones too, which arrive together with the end of the run", async () => {
    const height = vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(500);
    show();
    const list = await screen.findByTestId("waterfall");
    expect(list.scrollTop).toBe(500);
    await frame({ event: "hello", data: hint() });
    await wait(REFETCH_GAP_MS + 50);
    height.mockReturnValue(900);
    share.trace.mockResolvedValue({
      ...TRACE,
      execution: { ...TRACE.execution, status: "completed", ended_at: TRACE.execution.started_at, duration_ms: 1200 },
      steps: [...TRACE.steps, { ...TRACE.steps[0], id: "stp_last", ordinal: 99 }],
    });
    await frame({ event: "end", data: hint({ execution_status: "completed", last_seq: 9 }) });
    await vi.waitFor(() => expect(list.scrollTop).toBe(900), { timeout: 4_000 });
    height.mockRestore();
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

  it("asks who is here as soon as somebody asks for control, and offers the hand-off until it knows", async () => {
    const LEE = { ...SESSION.participant, id: "ptc_00000000000000000000000000000012", display_name: "Lee" };
    show();
    await screen.findByTestId("people-here");
    await frame({ event: "hello", data: hint() });
    await wait(REFETCH_GAP_MS + 50);
    let answer!: (presence: Presence) => void;
    share.heartbeat.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    const sent = share.heartbeat.mock.calls.length;
    // Lee joined and asked after this page's last heartbeat, which says only "you and Sam".
    share.control.mockResolvedValue({ ...CONTROL, control_requests: [{ participant: LEE, requested_at: "2026-11-15T17:00:00.000Z" }] });
    await frame({ event: "changed", data: hint({ control_revision: 1 }) });
    expect(await screen.findByRole("button", { name: "Hand off to Lee" })).toBeEnabled();
    expect(region()).not.toHaveTextContent("aren't here");
    expect(share.heartbeat).toHaveBeenCalledTimes(sent + 1);
    await act(async () => answer(HERE));
    expect(region()).toHaveTextContent("They aren't here right now");
    expect(screen.queryByRole("button", { name: "Hand off to Lee" })).toBeNull();
  });

  it("doesn't call somebody away by a heartbeat sent before this page saw their request", async () => {
    const LEE = { ...SESSION.participant, id: "ptc_00000000000000000000000000000012", display_name: "Lee" };
    show();
    await screen.findByTestId("people-here");
    await frame({ event: "hello", data: hint() });
    await wait(REFETCH_GAP_MS + 50);
    const answers: ((presence: Presence) => void)[] = [];
    share.heartbeat.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
    await act(async () => document.dispatchEvent(new Event("visibilitychange")));
    expect(answers).toHaveLength(1);
    share.control.mockResolvedValue({ ...CONTROL, control_requests: [{ participant: LEE, requested_at: "2026-11-15T17:00:00.000Z" }] });
    await frame({ event: "changed", data: hint({ control_revision: 1 }) });
    expect(await screen.findByRole("button", { name: "Hand off to Lee" })).toBeEnabled();
    expect(answers).toHaveLength(2);
    // The older heartbeat answers after the request showed up, but it was sent before.
    await act(async () => answers[0](HERE));
    expect(screen.getByRole("button", { name: "Hand off to Lee" })).toBeEnabled();
    expect(region()).not.toHaveTextContent("aren't here");
    await act(async () => answers[1](HERE));
    expect(region()).toHaveTextContent("They aren't here right now");
  });

  it("asks who is here again when a request is answered with somebody else in control", async () => {
    share.control.mockResolvedValue(UNDER_KIM);
    share.heartbeat.mockResolvedValue({ ...HERE, lease_remaining_ms: 0 });
    show();
    const take = await screen.findByRole("button", { name: "Take control" });
    // Kim came back just before the click: the gateway records a request instead.
    const asked = { ...UNDER_KIM, control_requests: [{ participant: SESSION.participant, requested_at: "2026-11-15T17:00:00.000Z" }] };
    share.requestControl.mockResolvedValue(asked);
    share.control.mockResolvedValue(asked);
    share.heartbeat.mockResolvedValue({ ...HERE, lease_remaining_ms: 28_000 });
    const sent = share.heartbeat.mock.calls.length;
    await act(async () => take.click());
    await vi.waitFor(() => expect(region()).toHaveTextContent("You asked for control. Kim (name not verified) can hand it to you."));
    expect(share.heartbeat.mock.calls.length).toBeGreaterThan(sent);
    expect(region()).not.toHaveTextContent("is away");
  });
});

describe("an agent that stops asking for requests", () => {
  /** Answers as the server does: a new object each time, also when nothing in it has changed. */
  const polls = (lastPollAt: () => string | null, control: RunControl = CONTROL) =>
    share.control.mockImplementation(async () => ({ ...control, sdk_last_poll_at: lastPollAt() }));
  const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
  const note = () => screen.queryByTestId("agent-silent");
  const start = async (status: StreamHint["execution_status"] = "running") => {
    vi.useFakeTimers();
    show();
    await pass(100);
    await frame({ event: "hello", data: hint({ execution_status: status }) });
  };

  it("is said once the same time has come back for 15 s, and taken back when it asks again", async () => {
    let at = "2026-12-28T12:26:46.736Z";
    polls(() => at);
    await start();
    await pass(12_000);
    expect(note()).not.toBeInTheDocument();
    await pass(10_000);
    expect(note()).toHaveTextContent(/for at least (19|20)\.0 s \(last at 12:26:46\.736 UTC\)/);
    expect(screen.getByText("No contact")).toBeInTheDocument();
    at = "2026-12-28T12:27:20.000Z";
    await pass(10_000);
    expect(note()).not.toBeInTheDocument();
    expect(screen.queryByText("No contact")).not.toBeInTheDocument();
  });

  it("is not said while it goes on asking", async () => {
    polls(() => new Date().toISOString());
    await start();
    await pass(60_000);
    expect(note()).not.toBeInTheDocument();
  });

  it("is not made up from a server that doesn't answer", async () => {
    polls(() => "2026-12-28T12:26:46.736Z");
    await start();
    share.control.mockRejectedValue(new ApiError("network_error", "offline"));
    await pass(60_000);
    expect(note()).not.toBeInTheDocument();
  });

  it("leaves a slow request to finish instead of replacing it", async () => {
    polls(() => "2026-12-28T12:26:46.736Z");
    await start();
    const calls = share.control.mock.calls.length;
    share.control.mockImplementation(() => new Promise(() => {}));
    await pass(35_000);
    expect(share.control).toHaveBeenCalledTimes(calls + 1);
  });

  it("is no longer asked about once the run has ended, or when it can't be controlled", async () => {
    polls(() => null, { ...CONTROL, controllable: false, state: null });
    await start();
    let calls = share.control.mock.calls.length;
    await pass(30_000);
    expect(share.control).toHaveBeenCalledTimes(calls);

    polls(() => "2026-12-28T12:26:46.736Z");
    await frame({ event: "end", data: hint({ execution_status: "completed", control_revision: 1 }) });
    await pass(5_000);
    calls = share.control.mock.calls.length;
    await pass(30_000);
    expect(share.control).toHaveBeenCalledTimes(calls);
    expect(note()).not.toBeInTheDocument();
  });
});
