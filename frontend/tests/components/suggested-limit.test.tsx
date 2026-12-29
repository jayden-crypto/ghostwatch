import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { LimitSuggestions } from "@/lib/api/types";

/** The backend's answer about a run of the detection bench (`refund_far_too_high`), its list of runs shortened to this one. */
const FOUND: LimitSuggestions = {
  suggestions: [
    {
      step_id: "stp_c45630e04cca469886dd3c0e0d02c3a2",
      observed: 50000,
      code: 'gw.max_value("amount", 20)',
      backtest: {
        tool_name: "refund",
        field: "amount",
        max_value: 20,
        good: { runs: 9, calls: 9, blocked: 3, not_checked: 0, runs_blocked: 3, highest: 50000 },
        other: { runs: 0, calls: 0, blocked: 0, not_checked: 0, runs_blocked: 0, highest: null },
        runs: [{ execution_id: "exe_863948abab8ee293d06218fc2931db20", started_at: "2026-12-29T22:06:22.141Z", good: true, blocked: 1, highest: 50000 }],
      },
    },
  ],
  reason: null,
};

const getLimitSuggestions = vi.fn<(id: string) => Promise<LimitSuggestions>>();
vi.mock("@/lib/api/client", () => ({ api: { getLimitSuggestions } }));
const { SuggestedLimit } = await import("@/components/investigation/suggested-limit");

const onOpenStep = vi.fn();
const show = (answer: LimitSuggestions) => {
  getLimitSuggestions.mockResolvedValue(answer);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <SuggestedLimit executionId="exe_863948abab8ee293d06218fc2931db20" onOpenStep={onOpenStep} />
    </QueryClientProvider>,
  );
};

beforeEach(() => {
  getLimitSuggestions.mockReset();
  onOpenStep.mockReset();
});

describe("SuggestedLimit", () => {
  it("shows the number, the line to copy and what the limit would have done", async () => {
    show(FOUND);
    const item = await screen.findByRole("listitem");
    expect(item).toHaveTextContent("refund got amount = 50000. The highest in an earlier good run was 20.");
    expect(item).toHaveTextContent('@gw.tool(limits=[gw.max_value("amount", 20)])');
    expect(item).toHaveTextContent("it would have stopped a call in 3 of 9 good runs and 0 of 0 others");
    expect(screen.getByRole("button", { name: "Copy the limit" })).toBeInTheDocument();
    expect(screen.getByText(/That doesn't mean that anything is wrong/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "refund" }));
    expect(onOpenStep).toHaveBeenCalledWith("stp_c45630e04cca469886dd3c0e0d02c3a2");
  });

  it("says so when JavaScript can't hold the number", async () => {
    show({ ...FOUND, suggestions: [{ ...FOUND.suggestions[0], observed: null }] });
    expect(await screen.findByRole("listitem")).toHaveTextContent("refund got amount = a number too large to show.");
  });

  it.each([
    ["no_numbers", /No tool of this run got a number/],
    ["too_few_good_runs", /at least 5 earlier good runs/],
    ["nothing_unusual", /No number was higher/],
  ] as const)("says why there is none: %s", async (reason, text) => {
    show({ suggestions: [], reason });
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.queryByRole("listitem")).not.toBeInTheDocument();
  });

  it("says that it couldn't be loaded", async () => {
    getLimitSuggestions.mockRejectedValue(new Error("no answer"));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <SuggestedLimit executionId="exe_1" onOpenStep={onOpenStep} />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("The suggestions could not be loaded")).toBeInTheDocument();
  });
});
