import { expect, test } from "@playwright/test";

/** A 1280 px laptop at 200% zoom leaves a page 640 px: the raw events scroll sideways, with their headings. */
test("the payload of a raw event can be reached in a narrow window", async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 700 });
  await page.goto("/executions/exe_0000000000000000000000000000000a?tab=events");
  const row = page.locator("li[data-event-id]").first();
  const payload = row.locator("code");
  const heading = page.getByText("Payload", { exact: true });
  await expect(row).toBeVisible({ timeout: 15_000 });
  await row.hover({ position: { x: 20, y: 10 } });
  await page.mouse.wheel(1_000, 0);
  await expect(payload).toBeInViewport({ ratio: 0.99 });
  await expect(heading).toBeInViewport({ ratio: 0.99 });
  const [column, title] = [await row.locator("div:has(> code)").first().boundingBox(), await heading.boundingBox()];
  expect(column!.width).toBeGreaterThan(100);
  expect(Math.abs(column!.x - title!.x)).toBeLessThan(2);
});

/** The same zoom on a 720 px high screen: the header fills the window, so the page has to scroll to the steps. */
for (const [tab, first] of [["", '[data-step-id], [role="row"], [role="treeitem"]'], ["?tab=events", "li[data-event-id] button"]] as const) {
  test(`a trace${tab} can be used in a short window`, async ({ page }) => {
    await page.setViewportSize({ width: 640, height: 360 });
    await page.goto(`/executions/exe_0000000000000000000000000000000a${tab}`);
    const panel = page.getByRole("tabpanel");
    await expect(panel.locator(first).first()).toBeAttached({ timeout: 15_000 });
    await page.mouse.move(400, 80);
    await page.mouse.wheel(0, 2_000);
    await expect(panel.locator(first).first()).toBeInViewport({ ratio: 0.9 });
    expect((await panel.boundingBox())!.height).toBeGreaterThan(200);
  });
}
