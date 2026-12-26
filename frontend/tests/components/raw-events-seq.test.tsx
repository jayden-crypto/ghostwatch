import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";

import type { EventListParams, StoredEvent } from "@/lib/api/types";

// 251 events whose seqs skip from 150 to 1000: seq 1050 is at index 200, on the second page, not the sixth.
const SEQS = [...Array.from({ length: 150 }, (_, index) => index + 1), ...Array.from({ length: 101 }, (_, index) => 1000 + index)];
const EVENTS: StoredEvent[] = SEQS.map((seq) => ({
  id: `evt_${String(seq).padStart(32, "0")}`,
  seq,
  type: "log",
  timestamp: "2026-12-26T10:00:00.000Z",
  received_at: "2026-12-26T10:00:00.100Z",
  payload: { level: "info", message: `line ${seq}`, step_id: null },
}));
const asked: number[] = [];
const api = {
  listEvents: async (_id: string, { limit = 50, offset = 0 }: EventListParams = {}) => {
    asked.push(offset);
    return { items: EVENTS.slice(offset, offset + limit), total: EVENTS.length, limit, offset };
  },
};
vi.mock("@/lib/api/client", () => ({ api }));

let RawEvents: typeof import("@/components/trace/raw-events").RawEvents;
let latestPageOf: typeof import("@/components/trace/raw-events").latestPageOf;
beforeAll(async () => {
  ({ RawEvents, latestPageOf } = await import("@/components/trace/raw-events"));
  Element.prototype.scrollIntoView = () => {};
});

const show = (focusedSeq: number) =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <RawEvents executionId="exe_1" focusedEventId={null} focusedSeq={focusedSeq} onOpenStep={() => {}} />
    </QueryClientProvider>,
  );

describe("RawEvents focused by seq", () => {
  it("starts on the page where the seq would be with no gaps", () => {
    expect([1, 200, 201, 1050].map(latestPageOf)).toEqual([0, 0, 200, 1000]);
  });

  it("opens an event on page 1", async () => {
    show(12);
    expect(await screen.findByRole("button", { name: "Hide payload of event 12" })).toBeVisible();
  });

  it("finds an event past page 1 when seqs skip numbers", async () => {
    asked.length = 0;
    show(1050);
    expect(await screen.findByRole("button", { name: "Hide payload of event 1050" })).toBeVisible();
    expect(asked).toEqual([1000, 200]);
    expect(screen.queryByText(/is not in this execution/)).toBeNull();
  });

  it("says so when there is no event with that seq", async () => {
    show(500);
    expect(await screen.findByRole("status")).toHaveTextContent("Event 500 is not in this execution's event log.");
  });
});
