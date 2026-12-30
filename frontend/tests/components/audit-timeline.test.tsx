import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AuditTimeline } from "@/components/control/audit-timeline";
import type { ControlChange, Intervention } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

const ROWS: Intervention[] = fixtures["interventions.list.finished"].items;
const href = (seq: number) => `/executions/exe/x?tab=events&seq=${seq}`;
const rowOf = (ordinal: number) => screen.getAllByTestId("audit-row")[ROWS.findIndex((row) => row.ordinal === ordinal)];

describe("AuditTimeline", () => {
  it("links each confirming and reading event, and names the actor as not verified", () => {
    render(<AuditTimeline rows={ROWS} total={ROWS.length} ended eventHref={href} />);
    expect(screen.getAllByTestId("audit-row")).toHaveLength(ROWS.length);
    const links = screen.getAllByRole("link").map((link) => link.getAttribute("href"));
    expect(links).toEqual([7, 12, 19, 22, 24].map(href));
    expect(within(rowOf(4)).getByText(/Read, by/)).toBeVisible();
    for (const row of screen.getAllByTestId("audit-row")) expect(within(row).getByText("(name not verified)")).toBeVisible();
  });

  it("puts the newest first when asked to", () => {
    const order = () => screen.getAllByTestId("audit-row").map((row) => row.textContent);
    const { rerender } = render(<AuditTimeline rows={ROWS} total={ROWS.length} ended />);
    const oldestFirst = order();
    rerender(<AuditTimeline rows={ROWS} total={ROWS.length} ended newestFirst />);
    expect(order()).toEqual([...oldestFirst].reverse());
  });

  it("shows rows without a confirming event as not confirmed, with no link", () => {
    render(<AuditTimeline rows={ROWS} total={ROWS.length} ended eventHref={href} />);
    for (const ordinal of [1, 6]) {
      const row = rowOf(ordinal);
      expect(row).not.toHaveAttribute("data-confirmed");
      expect(within(row).queryByRole("link")).toBeNull();
      expect(within(row).queryByText(/Confirmed by/)).toBeNull();
      expect(within(row).getByText(/^Not confirmed/)).toBeVisible();
    }
    expect(within(rowOf(6)).getByText(/Never read/)).toBeVisible();
  });

  it("shows event numbers as plain text where there is no events view, and says when only some rows are shown", () => {
    render(<AuditTimeline rows={ROWS.slice(0, 3)} total={ROWS.length} ended={false} />);
    expect(screen.queryAllByRole("link")).toHaveLength(0);
    expect(within(rowOf(2)).getByText("event 7")).toBeVisible();
    expect(screen.getByText(`Showing the first 3 of ${ROWS.length} pauses, resumes and instructions.`)).toBeVisible();
  });

  it("says so when nobody has done anything", () => {
    render(<AuditTimeline rows={[]} total={0} ended={false} />);
    expect(screen.getByText("Nobody has paused, resumed or instructed this run.")).toBeVisible();
  });
});

describe("AuditTimeline with control changes", () => {
  const first = ROWS[0];
  const priya = first.actor;
  const kim = { ...priya, id: "ptc_00000000000000000000000000000009", display_name: "Kim" };
  const at = (row: Intervention, ms: number) => new Date(Date.parse(row.created_at) + ms).toISOString();
  const CHANGES: ControlChange[] = [
    { ordinal: 1, changed_at: at(first, -60_000), reason: "joined", controller: priya, previous_controller: null },
    { ordinal: 2, changed_at: at(first, 1), reason: "handed_off", controller: kim, previous_controller: priya },
    { ordinal: 3, changed_at: at(first, 2), reason: "taken", controller: priya, previous_controller: kim },
    { ordinal: 4, changed_at: at(first, 3), reason: "released", controller: null, previous_controller: priya },
    { ordinal: 5, changed_at: at(first, 4), reason: "taken", controller: kim, previous_controller: null },
  ];

  it("merges them in by time and says what happened, never until when", () => {
    render(<AuditTimeline rows={[first]} total={1} changes={CHANGES} ended />);
    const items = screen.getAllByRole("listitem").map((item) => item.getAttribute("data-testid"));
    expect(items).toEqual(["control-change", "audit-row", "control-change", "control-change", "control-change", "control-change"]);
    const texts = screen.getAllByTestId("control-change").map((item) => item.textContent);
    expect(texts[0]).toMatch(/^Priya \(name not verified\) joined with a controller link and got control, /);
    expect(texts[1]).toMatch(/^Priya \(name not verified\) handed control to Kim \(name not verified\), /);
    expect(texts[2]).toMatch(/^Priya \(name not verified\) took control from Kim \(name not verified\), who was away, /);
    expect(texts[3]).toMatch(/^Priya \(name not verified\) gave up control, /);
    expect(texts[4]).toMatch(/^Kim \(name not verified\) took control, which nobody had, /);
    for (const text of texts) expect(text).not.toMatch(/until/);
  });

  it("shows the changes alone, and says when they could not be loaded", () => {
    render(<AuditTimeline rows={[]} total={0} changes={CHANGES.slice(0, 1)} ended />);
    expect(screen.getAllByTestId("control-change")).toHaveLength(1);
    expect(screen.queryByText(/Nobody has paused/)).toBeNull();
  });

  it("still shows the interventions when the changes failed to load", () => {
    render(<AuditTimeline rows={[first]} total={1} changesError={new Error("down")} ended />);
    expect(screen.getAllByTestId("audit-row")).toHaveLength(1);
    expect(screen.getByText("Who had control could not be loaded")).toBeVisible();
  });
});
