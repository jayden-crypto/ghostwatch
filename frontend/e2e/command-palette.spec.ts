/** "Jump to…" (Ctrl K) by keyboard: it opens anywhere, goes to a page, and gives the focus back when closed. */
import { expect as baseExpect, test } from "@playwright/test";

import { openPalette } from "./palette";

const expect = baseExpect.configure({ timeout: 15_000 });

test("the palette gives the focus back to where it was, however it was opened", async ({ page }) => {
  await page.goto("/settings");
  const button = page.getByRole("button", { name: /^Jump to/ });
  const link = page.getByRole("link", { name: "Anomalies" });
  await expect(link).toBeVisible();
  const palette = page.getByRole("dialog", { name: "Jump to" });
  // Closed, nothing of it is on the page.
  await expect(page.getByText("Go to a page.", { exact: true })).toHaveCount(0);

  await link.focus();
  await openPalette(page);
  await expect(palette).toHaveAccessibleDescription("Go to a page.");
  await expect(palette.getByRole("combobox")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(palette).toHaveCount(0);
  await expect(link).toBeFocused();

  await button.focus();
  await page.keyboard.press("Enter");
  await expect(palette.getByRole("combobox")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(button).toBeFocused();
});

test("the palette goes to the page that was typed", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  await openPalette(page);
  await page.getByRole("combobox").fill("replays");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/replays$/);
  await expect(page.getByRole("heading", { level: 1, name: "Replays" })).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});
