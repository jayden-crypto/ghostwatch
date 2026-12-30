import { expect, test } from "@playwright/test";

/** 640 × 360 px is what a page gets on a 1280 × 720 laptop at 200% zoom. */
test.use({ viewport: { width: 640, height: 360 } });

test("every part of the replay dialog can be reached in a short window", async ({ page }) => {
  await page.goto("/executions/exe_0000000000000000000000000000000a");
  await page.getByRole("button", { name: "Replay", exact: true }).click({ timeout: 15_000 });
  const dialog = page.getByRole("dialog", { name: "Replay this execution" });
  await expect(dialog).toBeInViewport({ ratio: 0.99 });
  await dialog.hover();
  await page.mouse.wheel(0, -2_000);
  await expect(dialog.getByRole("heading", { name: "Replay this execution" })).toBeInViewport({ ratio: 0.99 });
  await page.mouse.wheel(0, 2_000);
  await expect(dialog.getByRole("button", { name: "Request sandbox replay" })).toBeInViewport({ ratio: 0.99 });
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeInViewport({ ratio: 0.99 });
});

test("the last command of the menu can be reached in a short window", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("h1").first()).toBeVisible({ timeout: 15_000 });
  await page.keyboard.press("Control+k");
  const menu = page.getByRole("dialog");
  await expect(menu).toBeInViewport({ ratio: 0.99 });
  await page.keyboard.press("End");
  await expect(menu.getByRole("option").last()).toBeInViewport({ ratio: 0.99 });
});
