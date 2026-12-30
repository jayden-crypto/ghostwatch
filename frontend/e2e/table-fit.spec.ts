import { expect, test } from "@playwright/test";

/**
 * The lists fit in the windows of common laptops: the long text gives way, not the last columns. Those
 * could be reached by scrolling sideways, but nothing on the page said that there were more.
 */
const LISTS = [
  { path: "/executions", long: "Error" },
  { path: "/traces", long: "Error" },
  { path: "/investigations", long: "Summary" },
  { path: "/replays", long: "Note" },
];

for (const { path, long } of LISTS) {
  test(`${path} shows every column from 1024 px on`, async ({ page }) => {
    await page.goto(path);
    const table = page.locator("#main").getByRole("table");
    await expect(table.locator("a.row-link").first()).toBeAttached({ timeout: 15_000 });
    for (const width of [1024, 1280, 1366, 1400, 1440, 1920]) {
      await page.setViewportSize({ width, height: 900 });
      const hidden = () => table.evaluate((node) => node.parentElement!.scrollWidth - node.parentElement!.clientWidth);
      await expect.poll(hidden, `hidden at ${width} px`).toBe(0);
      const heading = table.getByRole("columnheader", { name: long });
      // The executions' error is left out below 1400 px.
      if (await heading.isVisible()) expect((await heading.boundingBox())!.width, `"${long}" at ${width} px`).toBeGreaterThan(125);
    }
  });
}

test("the overview's tiles show their whole text at 1440 px", async ({ page }) => {
  await page.goto("/");
  const detail = page.getByText("open, any time");
  await expect(detail).toBeVisible({ timeout: 15_000 });
  expect(await detail.evaluate((node) => node.scrollWidth - node.clientWidth)).toBe(0);
});
