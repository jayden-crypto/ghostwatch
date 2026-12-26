import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { Intervention } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

// The server's rows: changed between the tab's last poll and the run's end (Jayden's review of PR 73).
const FINAL: Intervention[] = fixtures["interventions.list.finished"].items;
const BEFORE: Intervention[] = FINAL.map((row) => ({ ...row, confirmed_by_seq: null, confirmed_at: null, read_by_seq: null, read_at: null }));
let rows = BEFORE;
const api = { listInterventions: async () => ({ items: rows, total: rows.length, limit: 200, offset: 0 }) };
vi.mock("@/lib/api/client", () => ({ api }));

const { ControlTab } = await import("@/components/trace/control-tab");

describe("ControlTab when the run ends", () => {
  it("fetches once more, so what was confirmed since its last poll shows", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 5_000 } } });
    const tab = (running: boolean) => (
      <QueryClientProvider client={client}>
        <ControlTab executionId="exe_1" running={running} />
      </QueryClientProvider>
    );
    const { rerender } = render(tab(true));
    expect(await screen.findAllByTestId("audit-row")).toHaveLength(FINAL.length);
    expect(screen.queryByRole("link")).toBeNull();

    rows = FINAL;
    rerender(tab(false));
    expect(await screen.findAllByRole("link")).toHaveLength(5);
  });
});
