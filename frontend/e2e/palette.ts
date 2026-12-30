import { expect, type Page } from "@playwright/test";

/**
 * Opens "Jump to…" with Ctrl K. The page can be read before its scripts have run, and a key pressed that early
 * does nothing (CI, 2026-12-30), so this presses again until the palette is there.
 */
export async function openPalette(page: Page) {
  const palette = page.getByRole("dialog", { name: "Jump to" });
  await expect(async () => {
    await page.keyboard.press("Control+k");
    await expect(palette).toBeVisible({ timeout: 1_000 });
  }).toPass({ timeout: 15_000 });
  return palette;
}
