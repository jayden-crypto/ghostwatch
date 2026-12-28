import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Presence, RunControl } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

const HERE: Presence = fixtures["presence.get"];
const [DANA] = HERE.people;
const CONTROL: RunControl = { ...fixtures["control.get"], controller: DANA };

const getPresence = vi.fn<(id: string) => Promise<Presence>>();
vi.mock("@/lib/api/client", () => ({ api: { getPresence } }));
const { PresenceRow } = await import("@/components/trace/presence-row");

const show = (running: boolean) =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <PresenceRow executionId={HERE.execution_id} running={running} control={CONTROL} />
    </QueryClientProvider>,
  );

beforeEach(() => {
  getPresence.mockReset().mockResolvedValue(HERE);
});

describe("PresenceRow", () => {
  it("shows who is on a running run, with who has control and nobody as you", async () => {
    show(true);
    expect(await screen.findByTestId("people-here")).toHaveTextContent("Here now (names not verified): Dana (has control) · Sam");
    expect(getPresence).toHaveBeenCalledWith(HERE.execution_id);
  });

  it("asks nothing and shows nothing once the run has ended", () => {
    const { container } = show(false);
    expect(container).toBeEmptyDOMElement();
    expect(getPresence).not.toHaveBeenCalled();
  });

  it("shows no row when nobody is here, or when the answer failed", async () => {
    getPresence.mockResolvedValueOnce({ ...HERE, people: [] });
    const empty = show(true);
    await vi.waitFor(() => expect(getPresence).toHaveBeenCalled());
    expect(empty.container).toBeEmptyDOMElement();
    empty.unmount();

    getPresence.mockRejectedValueOnce(new Error("down"));
    const failed = show(true);
    await vi.waitFor(() => expect(getPresence).toHaveBeenCalledTimes(2));
    expect(failed.container).toBeEmptyDOMElement();
  });
});

describe("PresenceRow after a hidden tab", () => {
  it("hides a list older than two polls until the new answer, and asks again when the tab is visible", async () => {
    show(true);
    expect(await screen.findByTestId("people-here")).toBeInTheDocument();
    // The tab was hidden for a minute, and the new answer hasn't come yet.
    getPresence.mockImplementation(() => new Promise(() => {}));
    const later = Date.now() + 60_000;
    const clock = vi.spyOn(Date, "now").mockReturnValue(later);
    try {
      const asked = getPresence.mock.calls.length;
      await act(async () => document.dispatchEvent(new Event("visibilitychange")));
      expect(screen.queryByTestId("people-here")).toBeNull();
      expect(getPresence.mock.calls.length).toBeGreaterThan(asked);
    } finally {
      clock.mockRestore();
    }
  });
});
