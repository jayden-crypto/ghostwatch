import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { createMockApi, type MockState } from "@/lib/api/mock";
import type { Anomaly, ExecutionSummary, RunControl } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

let state: MockState = null;
const mock = createMockApi({ latency: () => 0, state: () => state });
const api = { ...mock };
vi.mock("@/lib/api/client", () => ({ api }));
vi.mock("next/navigation", async () => {
  const { useSyncExternalStore } = await import("react");
  const subscribe = (listener: () => void) => {
    window.addEventListener("urlchange", listener);
    return () => window.removeEventListener("urlchange", listener);
  };
  return { useSearchParams: () => new URLSearchParams(useSyncExternalStore(subscribe, () => window.location.search)) };
});
const { ControlRoomView, RUNS_SHOWN } = await import("@/components/control-room/control-room-view");

const [AGENT] = fixtures["agents.list"].items.filter((agent) => agent.name === "Support Triage");
const RUN: ExecutionSummary = { ...fixtures["executions.list"].items.find((run) => run.status === "running")!, agent_id: AGENT.id, anomaly_count: 0 };
const page = <T,>(items: T[], total = items.length) => ({ items, total, limit: 50, offset: 0 });
const CONTROL: RunControl = { ...fixtures["control.get"], execution_id: RUN.id, state: "running", paused_since: null, held_before: null, controller: null };
const ANOMALY: Anomaly = { ...fixtures["anomalies.list"].items[0], execution_id: RUN.id, title: "issue_refund called 4 times" };

function show() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ControlRoomView />
    </QueryClientProvider>,
  );
}
const card = () => screen.findByRole("region", { name: AGENT.name });
const run = async () => within(await screen.findByTestId("control-room-run"));

beforeEach(() => {
  state = null;
  window.history.replaceState(null, "", "/control-room");
  Object.assign(api, mock);
  api.listExecutions = async () => page([RUN]);
  api.listAnomalies = async () => page<Anomaly>([]);
  api.getControl = async () => CONTROL;
});

describe("Control room", () => {
  it("shows what holds a paused run, for how long, and who has control with the name marked as unverified", async () => {
    api.getControl = async () => ({
      ...CONTROL,
      state: "paused",
      paused_since: new Date(Date.now() - 5_000).toISOString(),
      held_before: { step_type: "tool_call", name: "issue_refund" },
      controller: { id: "ptc_1", display_name: "Dana", name_verified: false, role: "controller" },
    });
    show();
    const row = await run();
    expect(await row.findByText("Paused")).toBeInTheDocument();
    expect(row.getByText("issue_refund")).toBeInTheDocument();
    expect(row.getByText("Waiting for somebody to resume it")).toBeInTheDocument();
    expect(row.getByText("Dana").parentElement).toHaveTextContent("Dana (name not verified) has control");
    expect(row.getAllByRole("link")[0]).toHaveAttribute("href", `/executions/${RUN.id}`);
    expect(screen.getByRole("button", { name: "Needs attention 1" })).toBeInTheDocument();
  });

  it("counts a pause that was asked for, before the agent has got to it", async () => {
    api.getControl = async () => ({ ...CONTROL, state: "pause_requested" });
    show();
    expect(await (await run()).findByText("Somebody asked for a pause")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Needs attention 1" })).toBeInTheDocument();
  });

  it("says that there is no contact once an agent has stopped asking for requests", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let lastPollAt = "2026-12-28T12:26:46.736Z";
      api.getControl = async () => ({ ...CONTROL, sdk_last_poll_at: lastPollAt });
      show();
      const row = await run();
      await act(() => vi.advanceTimersByTimeAsync(10_000));
      expect(row.queryByText("No contact")).toBeNull();
      await act(() => vi.advanceTimersByTimeAsync(12_000));
      expect(row.getByText("No contact")).toBeInTheDocument();
      expect(row.getByText(/The agent has stopped answering/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Needs attention 1" })).toBeInTheDocument();
      lastPollAt = "2026-12-28T12:27:20.000Z";
      await act(() => vi.advanceTimersByTimeAsync(6_000));
      expect(row.queryByText("No contact")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("names an open anomaly of a live run and links to it", async () => {
    api.listAnomalies = async () => page([ANOMALY]);
    show();
    const row = await run();
    expect(await row.findByRole("link", { name: ANOMALY.title })).toHaveAttribute("href", `/executions/${RUN.id}?anomaly=${ANOMALY.id}`);
    expect(screen.getByRole("button", { name: "Needs attention 1" })).toBeInTheDocument();
  });

  it("says when a run can't be controlled, and nothing about control while that isn't known", async () => {
    api.getControl = async () => ({ ...CONTROL, controllable: false, state: null });
    show();
    expect(await (await run()).findByText("Can't be controlled")).toBeInTheDocument();
  });

  it("says nothing about control when it could not be loaded", async () => {
    api.getControl = async () => Promise.reject(new Error("down"));
    show();
    const row = await run();
    expect(row.queryByText(/control/)).toBeNull();
    expect(row.getByText("Running")).toBeInTheDocument();
  });

  it("keeps only the runs that need attention, and says so when there are none", async () => {
    const other = { ...RUN, id: "exe_other" };
    api.listExecutions = async () => page([RUN, other]);
    api.listAnomalies = async () => page([ANOMALY]);
    show();
    await screen.findByRole("button", { name: "Needs attention 1" });
    expect(await screen.findAllByTestId("control-room-run")).toHaveLength(2);
    window.history.replaceState(null, "", "/control-room?show=attention");
    window.dispatchEvent(new Event("urlchange"));
    await vi.waitFor(() => expect(screen.getAllByTestId("control-room-run")).toHaveLength(1));
    expect(screen.getAllByRole("region")).toHaveLength(1);
  });

  it("puts the filter in the address", async () => {
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Needs attention 0" }));
    expect(window.location.search).toBe("?show=attention");
  });

  it("tells how an idle agent's last run went, and that another never ran", async () => {
    api.listExecutions = async () => page<ExecutionSummary>([]);
    show();
    const failed = fixtures["agents.list"].items.find((agent) => agent.stats.running === 0 && agent.stats.last_execution?.status === "failed")!;
    const idle = within(await screen.findByRole("region", { name: failed.name }));
    expect(idle.getByRole("link", { name: /No live runs\. The last one failed/ })).toHaveAttribute("href", `/executions/${failed.stats.last_execution!.id}`);
    expect(screen.getByText("It has never run.")).toBeInTheDocument();
  });

  it("says when there are more live runs than it shows", async () => {
    api.listExecutions = async () => page([RUN], RUNS_SHOWN + 10);
    show();
    expect(await screen.findByText(/The newest 1 of 40 runs that are going/)).toBeInTheDocument();
    expect(await card()).toBeInTheDocument();
  });

  it("points to the Connect page when no agent has ever run", async () => {
    Object.assign(api, mock);
    state = "empty";
    show();
    expect(await screen.findByRole("link", { name: "Connect an agent" })).toHaveAttribute("href", "/connect");
  });
});
