import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AuditTimeline } from "@/components/control/audit-timeline";
import type { Intervention } from "@/lib/api/types";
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
    expect(screen.getByText(`Showing the first 3 of ${ROWS.length}.`)).toBeVisible();
  });

  it("says so when nobody has done anything", () => {
    render(<AuditTimeline rows={[]} total={0} ended={false} />);
    expect(screen.getByText("Nobody has paused, resumed or instructed this run.")).toBeVisible();
  });
});
