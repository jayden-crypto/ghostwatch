import { expect as baseExpect, test } from "@playwright/test";

/**
 * The share dialog (plan A1) against the mock, on the running controllable run exe_…4a. The mock world
 * is rebuilt on every page load, so a link made here can't be opened in a new load: joining with a new
 * link is checked against a real backend.
 */
const expect = baseExpect.configure({ timeout: 15_000 });

test("creates a viewer link, shows it once, and revokes it after a confirm", async ({ page }) => {
  await page.goto("/executions/exe_0000000000000000000000000000004a");
  await page.getByRole("button", { name: "Share" }).click();
  const dialog = page.getByRole("dialog", { name: "Share this run" });
  await expect(dialog.getByTestId("share-link")).toHaveCount(2);

  await dialog.getByLabel(/^Label/).fill("e2e");
  await dialog.getByRole("button", { name: "Create viewer link" }).click();
  const created = dialog.getByTestId("created-link");
  await expect(created.getByRole("textbox")).toHaveValue(/^\/live#t=gws_[A-Za-z0-9_-]{43}$/);
  await expect(created).toContainText("No public address is set on the backend");
  const row = dialog.getByTestId("share-link").filter({ hasText: "e2e" });
  await expect(row).toHaveAttribute("data-state", "active");

  await row.getByRole("button", { name: "Revoke" }).click();
  await row.getByRole("button", { name: "Revoke link" }).click();
  await expect(row).toHaveAttribute("data-state", "revoked");
  await expect(row.getByRole("button", { name: "Revoke" })).toHaveCount(0);

  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Share" }).click();
  await expect(dialog.getByTestId("share-link")).toHaveCount(3);
  await expect(dialog.getByTestId("created-link")).toHaveCount(0);
});

test("a controller link the run already has is refused, and the one in the way is marked", async ({ page }) => {
  await page.goto("/executions/exe_0000000000000000000000000000004a");
  await page.getByRole("button", { name: "Share" }).click();
  const dialog = page.getByRole("dialog", { name: "Share this run" });
  await expect(dialog.getByTestId("share-link")).toHaveCount(2);
  await dialog.getByText("Also pause, resume and instruct the run.").click();
  await dialog.getByRole("button", { name: "Create controller link" }).click();
  await expect(dialog.getByRole("alert")).toContainText("This run already has a controller link");
  await expect(dialog.locator("[data-blocking]")).toHaveCount(1);
});
