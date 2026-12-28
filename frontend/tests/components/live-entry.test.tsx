import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/errors";
import type { ShareApi } from "@/lib/api/share-client";
import type { ShareSession } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

const DANA: ShareSession = fixtures["share.session"];
const SAM: ShareSession = { ...DANA, participant: { ...DANA.participant, id: "ptc_sam", display_name: "Sam", role: "viewer" } };
const TOKEN = "gws_TESTTOKEN";
const noSeat = () => Promise.reject(new ApiError("unauthorized", "No participant.", 401));

// The live view, shown once joined, gets a trace that never arrives and a stream that never speaks.
const share = {
  session: vi.fn<ShareApi["session"]>(),
  join: vi.fn<ShareApi["join"]>(),
  trace: vi.fn<ShareApi["trace"]>(() => new Promise(() => {})),
  hint: vi.fn<ShareApi["hint"]>(() => new Promise(() => {})),
  heartbeat: vi.fn<ShareApi["heartbeat"]>(() => new Promise(() => {})),
  openStream: vi.fn<ShareApi["openStream"]>(() => ({ close() {} })),
};
vi.mock("@/lib/api/share-client", () => ({ shareApi: share }));
const { LiveEntry } = await import("@/components/live/live-entry");

function openAt(hash: string) {
  window.history.replaceState(null, "", `/live${hash}`);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <LiveEntry />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  share.session.mockReset();
  share.join.mockReset();
});
afterEach(() => window.history.replaceState(null, "", "/"));

describe("LiveEntry", () => {
  it("asks for the link when there is no token and no seat", async () => {
    share.session.mockImplementation(noSeat);
    openAt("");
    expect(await screen.findByRole("heading", { name: "Open the link you were sent" })).toBeInTheDocument();
    expect(share.join).not.toHaveBeenCalled();
  });

  it("shows the seat this browser already has when there is no token", async () => {
    share.session.mockResolvedValue(DANA);
    openAt("");
    expect(await screen.findByText(/You joined as/)).toHaveTextContent("You joined as Dana (name not verified), with a controller link.");
    expect(screen.getByLabelText("Loading the run")).toBeInTheDocument();
  });

  it("joins with the token and the trimmed name, then drops the fragment", async () => {
    share.session.mockImplementation(noSeat);
    share.join.mockResolvedValue(SAM);
    openAt(`#t=${TOKEN}`);
    const name = await screen.findByRole("textbox", { name: "Your name" });
    expect(name).toHaveAccessibleDescription(/Not verified/);
    await userEvent.type(name, "  Sam ");
    await userEvent.click(screen.getByRole("button", { name: "Join" }));
    expect(await screen.findByText(/You joined as/)).toHaveTextContent("Sam (name not verified), with a viewer link");
    expect(share.join).toHaveBeenCalledWith(TOKEN, { display_name: "Sam" });
    expect(window.location.hash).toBe("");
    expect(window.location.pathname).toBe("/live");
  });

  it("warns before a join could give up a controller seat", async () => {
    share.session.mockResolvedValue(DANA);
    openAt(`#t=${TOKEN}`);
    expect(await screen.findByRole("textbox", { name: "Your name" })).toHaveValue("Dana");
    const note = screen.getByRole("note");
    expect(note).toHaveTextContent("You have a controller seat in this browser, as Dana.");
    expect(note).toHaveTextContent("joining it gives up that seat, and you can't get it back");
    expect(note).toHaveTextContent("you stay Dana: a new name isn't used");
  });

  it("only mentions an earlier viewer seat", async () => {
    share.session.mockResolvedValue(SAM);
    openAt(`#t=${TOKEN}`);
    expect(await screen.findByText(/joined a run before as/)).toHaveTextContent(
      "This browser joined a run before as Sam. If it's the link you joined with before, you stay Sam",
    );
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("checks the name before sending it", async () => {
    share.session.mockImplementation(noSeat);
    openAt(`#t=${TOKEN}`);
    await userEvent.click(await screen.findByRole("button", { name: "Join" }));
    expect(screen.getByRole("textbox", { name: "Your name" })).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText("Type a name of 1 to 40 characters.")).toBeInTheDocument();
    expect(share.join).not.toHaveBeenCalled();
  });

  it.each([
    [new ApiError("unauthorized", "Bad link.", 401), /doesn't work any more/],
    [new ApiError("controller_link_claimed", "Claimed.", 409), /already joined with this controller link/],
    [new ApiError("network_error", "Could not reach the share server. Check your connection."), /Could not reach the share server/],
  ])("explains a failed join (%s) and keeps the fragment", async (error, message) => {
    share.session.mockImplementation(noSeat);
    share.join.mockRejectedValue(error);
    openAt(`#t=${TOKEN}`);
    await userEvent.type(await screen.findByRole("textbox", { name: "Your name" }), "Sam");
    await userEvent.click(screen.getByRole("button", { name: "Join" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(message);
    expect(alert.textContent).not.toContain(TOKEN);
    expect(window.location.hash).toBe(`#t=${TOKEN}`);
    expect(screen.getByRole("button", { name: "Join" })).toBeEnabled();
  });

  it("puts a validation error from the server under the name", async () => {
    share.session.mockImplementation(noSeat);
    share.join.mockRejectedValue(
      new ApiError("validation_error", "Invalid.", 422, [{ loc: ["body", "display_name"], msg: "Too long." }]),
    );
    openAt(`#t=${TOKEN}`);
    await userEvent.type(await screen.findByRole("textbox", { name: "Your name" }), "Sam");
    await userEvent.click(screen.getByRole("button", { name: "Join" }));
    expect(await screen.findByText("Too long.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("offers a retry when the share server can't be reached", async () => {
    share.session.mockRejectedValueOnce(new ApiError("network_error", "Could not reach the share server."));
    share.session.mockImplementation(noSeat);
    openAt(`#t=${TOKEN}`);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("textbox", { name: "Your name" })).toBeInTheDocument();
  });

  it("starts over when a new link is pasted into the open page", async () => {
    share.session.mockImplementation(noSeat);
    openAt("");
    await screen.findByRole("heading", { name: "Open the link you were sent" });
    window.location.hash = `#t=${TOKEN}`;
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Your name" })).toBeInTheDocument());
  });
});
