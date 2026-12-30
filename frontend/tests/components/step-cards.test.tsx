import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { StepCards } from "@/components/live/step-cards";
import type { Step } from "@/lib/api/types";
import { buildTree } from "@/lib/trace/tree";
import { fixtures } from "@/mocks/fixtures";

const [BASE] = fixtures["share.trace"].steps;
const step = (id: string, over: Partial<Step> = {}): Step => ({ ...BASE, id, name: id, parent_step_id: null, status: "completed", error: null, metadata: {}, attempt: 1, ...over });
const STEPS = [
  step("order1", { ordinal: 1, metadata: { title: "Desk lamp", summary: "Paid $42.00" } }),
  step("look_up", { ordinal: 2, parent_step_id: "order1" }),
  step("cleanup", { ordinal: 3 }),
  step("order2", { ordinal: 4, status: "running", ended_at: null, duration_ms: null, metadata: { title: "Office chair" } }),
  step("assess", { ordinal: 5, parent_step_id: "order2", metadata: { summary: "Nothing new" } }),
];

function show(steps = STEPS, held: string | null = null, onSelect = vi.fn()) {
  render(
    <StepCards
      roots={buildTree(steps).roots}
      held={held ? { step_type: "tool_call", name: held } : null}
      nowOffset={9_000}
      selectedId={null}
      onSelect={onSelect}
      followEnd={false}
    />,
  );
  return onSelect;
}
const cards = () => screen.getAllByTestId("step-card");

describe("StepCards", () => {
  it("shows a card per titled step, with the running one open and the others closed", async () => {
    show();
    expect(cards()).toHaveLength(2);
    const [lamp, chair] = cards().map((card) => within(card));
    expect(lamp.getByRole("button")).toHaveAttribute("aria-expanded", "false");
    expect(lamp.getByText("Paid $42.00")).toBeInTheDocument();
    expect(lamp.queryByText("look_up")).toBeNull();
    expect(chair.getByText("assess")).toBeInTheDocument();
    expect(chair.getByText("Nothing new")).toBeInTheDocument();
    await userEvent.click(lamp.getByRole("button"));
    expect(lamp.getByText("look_up")).toBeInTheDocument();
  });

  it("keeps a step without a title in its place, as a line of its own", async () => {
    const onSelect = show();
    const line = screen.getByRole("button", { name: /cleanup/ });
    expect(cards().some((card) => card.contains(line))).toBe(false);
    await userEvent.click(line);
    expect(onSelect).toHaveBeenCalledWith("cleanup");
  });

  it("puts the step a pause holds into the card that is running, also when somebody has closed it", async () => {
    show(STEPS, "issue_refund");
    const chair = within(cards()[1]);
    expect(chair.getByTestId("held-step")).toHaveTextContent("issue_refundNot startedHeld");
    await userEvent.click(chair.getByRole("button", { name: /Office chair/ }));
    expect(chair.queryByText("assess")).toBeNull();
    expect(chair.getByTestId("held-step")).toBeVisible();
  });

  it("puts it on its own between two cards", () => {
    show(STEPS.slice(0, 2), "refund_request");
    expect(within(cards()[0]).queryByTestId("held-step")).toBeNull();
    expect(screen.getByTestId("held-step")).toHaveTextContent("refund_request");
  });
});
