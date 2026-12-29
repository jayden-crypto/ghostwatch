import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api/errors";
import { createMockApi } from "@/lib/api/mock";
import type { ShareLinkCreated } from "@/lib/api/types";

let mock = createMockApi({ latency: () => 0, state: () => null });
/** Set by a test to replace the next createShareLink answer. */
let nextCreate: (() => Promise<ShareLinkCreated>) | null = null;
const revoked: string[] = [];
const api = new Proxy(
  {},
  {
    get: (_target, method: string) => {
      if (method === "createShareLink" && nextCreate) return nextCreate;
      if (method === "revokeShareLink")
        return (executionId: string, linkId: string) => {
          revoked.push(linkId);
          return mock.revokeShareLink(executionId, linkId);
        };
      return (mock as unknown as Record<string, unknown>)[method];
    },
  },
);
vi.mock("@/lib/api/client", () => ({ api }));
const { ShareButton } = await import("@/components/share/share-dialog");

// A running controllable run that the fixtures give a claimed controller link and a viewer link.
const RUNNING = { id: "exe_0000000000000000000000000000004a", status: "running" } as const;
const ENDED = { id: "exe_00000000000000000000000000000008", status: "completed" } as const;

function open(execution: { id: string; status: "running" | "completed" }) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TooltipProvider>
        <ShareButton execution={execution} />
      </TooltipProvider>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}
const dialog = () => within(screen.getByRole("dialog"));

beforeEach(() => {
  mock = createMockApi({ latency: () => 0, state: () => null });
  nextCreate = null;
  revoked.length = 0;
});

describe("ShareButton", () => {
  it("lists the run's links, with typed names marked as not verified", async () => {
    const user = open(RUNNING);
    await user.click(screen.getByRole("button", { name: "Share" }));
    const rows = await dialog().findAllByTestId("share-link");
    expect(rows).toHaveLength(2);
    const controller = rows.find((row) => row.textContent?.startsWith("Controller"))!;
    expect(controller).toHaveAttribute("data-state", "active");
    expect(within(controller).getByText("(name not verified)")).toBeVisible();
  });

  it("shows a new link once: the path when no public origin is set, and nothing after closing", async () => {
    const user = open(RUNNING);
    await user.click(screen.getByRole("button", { name: "Share" }));
    await user.type(dialog().getByLabelText(/^Label/), "on-call");
    await user.click(dialog().getByRole("button", { name: "Create viewer link" }));
    const created = await dialog().findByTestId("created-link");
    const field = within(created).getByLabelText("Viewer link created");
    expect((field as HTMLInputElement).value).toMatch(/^\/live#t=gws_/);
    expect(created).toHaveTextContent("this is the only time it is shown");
    expect(created).toHaveTextContent("No public address is set on the backend");
    await waitFor(() => expect(dialog().getAllByTestId("share-link")).toHaveLength(3));
    expect(dialog().getByText("on-call")).toBeVisible();

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await user.click(screen.getByRole("button", { name: "Share" }));
    await dialog().findAllByTestId("share-link");
    expect(dialog().queryByTestId("created-link")).toBeNull();
    expect(document.body.textContent).not.toContain((field as HTMLInputElement).value);
  });

  it("shows the full address when the backend has a public origin", async () => {
    nextCreate = async () => ({ ...(await mock.createShareLink(RUNNING.id, { role: "viewer" })), join_url: "https://demo.example/live#t=gws_x" });
    const user = open(RUNNING);
    await user.click(screen.getByRole("button", { name: "Share" }));
    await user.click(dialog().getByRole("button", { name: "Create viewer link" }));
    const created = await dialog().findByTestId("created-link");
    expect(within(created).getByRole("textbox")).toHaveValue("https://demo.example/live#t=gws_x");
    expect(created).not.toHaveTextContent("No public address");
  });

  it("makes another controller link for a run that already has one", async () => {
    const user = open(RUNNING);
    await user.click(screen.getByRole("button", { name: "Share" }));
    await dialog().findAllByTestId("share-link");
    await user.click(dialog().getByRole("radio", { name: /Controller/ }));
    await user.click(dialog().getByRole("button", { name: "Create controller link" }));
    expect(await dialog().findByTestId("created-link")).toBeVisible();
    expect(dialog().queryByRole("alert")).not.toBeInTheDocument();
  });

  for (const [code, text] of [
    ["run_not_controllable", "only have viewer links"],
    ["execution_already_terminal", "The run has ended"],
  ] as const) {
    it(`shows a ${code} refusal`, async () => {
      nextCreate = () => Promise.reject(new ApiError(code, "Refused by the server.", 409));
      const user = open(RUNNING);
      await user.click(screen.getByRole("button", { name: "Share" }));
      await user.click(dialog().getByRole("radio", { name: /Controller/ }));
      await user.click(dialog().getByRole("button", { name: "Create controller link" }));
      const alert = await dialog().findByRole("alert");
      expect(alert).toHaveTextContent(text);
      expect(alert).toHaveTextContent("Refused by the server.");
    });
  }

  it("says why a label was refused, and keeps it in the field to correct", async () => {
    const user = open(RUNNING);
    await user.click(screen.getByRole("button", { name: "Share" }));
    const label = dialog().getByLabelText(/^Label/);
    await user.type(label, "on\u202ecall");
    await user.click(dialog().getByRole("button", { name: "Create viewer link" }));
    expect(await dialog().findByRole("alert")).toHaveTextContent("A label can't contain line breaks, control characters");
    expect(label).toHaveValue("on\u202ecall");
    expect(dialog().queryByTestId("created-link")).not.toBeInTheDocument();
  });

  it("offers only viewer links for a run that has ended", async () => {
    const user = open(ENDED);
    await user.click(screen.getByRole("button", { name: "Share" }));
    expect(dialog().getByRole("radio", { name: /Controller/ })).toBeDisabled();
    expect(dialog().getByRole("radio", { name: /Viewer/ })).toBeChecked();
  });

  it("revokes a link only after it is confirmed, saying what that does", async () => {
    const user = open(RUNNING);
    await user.click(screen.getByRole("button", { name: "Share" }));
    const rows = await dialog().findAllByTestId("share-link");
    const controller = rows.find((row) => row.textContent?.startsWith("Controller"))!;
    await user.click(within(controller).getByRole("button", { name: "Revoke" }));
    expect(revoked).toEqual([]);
    const confirm = within(controller).getByRole("group", { name: "Confirm revoking this link" });
    expect(confirm).toHaveTextContent("can't be turned back on");
    expect(confirm).toHaveTextContent("nobody has it afterwards");

    await user.click(within(confirm).getByRole("button", { name: "Keep it" }));
    expect(within(controller).queryByRole("group")).toBeNull();
    await user.click(within(controller).getByRole("button", { name: "Revoke" }));
    await user.click(within(controller).getByRole("button", { name: "Revoke link" }));
    expect(revoked).toHaveLength(1);
    await waitFor(() => expect(dialog().getAllByTestId("share-link").find((row) => row.textContent?.startsWith("Controller"))).toHaveAttribute("data-state", "revoked"));
  });
});
