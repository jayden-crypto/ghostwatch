import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api/errors";
import { createMockApi } from "@/lib/api/mock";
import type { Trace } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

const finished = fixtures["executions.trace.exe_0000000000000000000000000000000a"];
const running: Trace = { ...finished, execution: { ...finished.execution, status: "running", ended_at: null, duration_ms: null, error: null } };

const getTrace = vi.fn<() => Promise<Trace>>();
vi.mock("@/lib/api/client", () => ({ api: { ...createMockApi({ latency: () => 0, state: () => null }), getTrace } }));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(window.location.search) }));

const { TRACE_POLL_MS } = await import("@/lib/api/hooks");
const { TraceView } = await import("@/components/trace/trace-view");

const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const show = async () => {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TooltipProvider>
        <TraceView executionId={running.execution.id} />
      </TooltipProvider>
    </QueryClientProvider>,
  );
  await pass(10);
};
const views = () => screen.queryByRole("tablist", { name: "Execution views" });

beforeEach(() => void vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  getTrace.mockReset();
});

describe("a running trace whose refresh fails", () => {
  it("stays on screen, says that it is old, and recovers by itself", async () => {
    getTrace.mockResolvedValueOnce(running).mockRejectedValueOnce(new ApiError("network_error", "No answer from the backend.")).mockResolvedValue(running);
    await show();
    const before = views();
    expect(before).toBeInTheDocument();
    expect(screen.queryByText(/could not be refreshed/)).not.toBeInTheDocument();
    await pass(TRACE_POLL_MS);
    expect(getTrace).toHaveBeenCalledTimes(2);
    expect(screen.getByText(/could not be refreshed/)).toHaveTextContent(/No answer from the backend\..*as it was at \d\d:\d\d:\d\d/);
    expect(views()).toBe(before); // the same element: what was open and scrolled to is still there
    await pass(TRACE_POLL_MS);
    expect(screen.queryByText(/could not be refreshed/)).not.toBeInTheDocument();
    expect(views()).toBe(before);
  });

  it("is replaced when the backend says that the run does not exist", async () => {
    getTrace.mockResolvedValueOnce(running).mockRejectedValue(new ApiError("not_found", "Execution not found.", 404));
    await show();
    await pass(TRACE_POLL_MS);
    expect(screen.getByText("This execution does not exist")).toBeInTheDocument();
    expect(views()).not.toBeInTheDocument();
  });

  it("shows only the error when nothing was loaded before", async () => {
    getTrace.mockRejectedValue(new ApiError("network_error", "No answer from the backend."));
    await show();
    expect(screen.getByText("This trace could not be loaded")).toBeInTheDocument();
    expect(screen.queryByText(/could not be refreshed/)).not.toBeInTheDocument();
  });
});
