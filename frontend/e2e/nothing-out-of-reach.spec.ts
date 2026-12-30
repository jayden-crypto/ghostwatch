import { expect, test } from "@playwright/test";

/**
 * Long values and wide tables stay within the page, or can be scrolled to. 1024 px is a small laptop, and
 * 640 px is what a page gets on a 1280 px laptop at 200% zoom.
 */
for (const width of [1024, 640]) {
  test.describe(`${width} px wide`, () => {
    test.use({ viewport: { width, height: 800 } });

    for (const path of ["/investigations/exe_0000000000000000000000000000000a", "/anomalies"]) {
      test(`the evidence on ${path} is no wider than the page`, async ({ page }) => {
        await page.goto(path);
        await expect(page.getByText("observed", { exact: true }).first()).toBeVisible({ timeout: 15_000 });
        const [shown, needed] = await page.locator("main").evaluate((main) => [main.clientWidth, main.scrollWidth]);
        expect(needed).toBeLessThanOrEqual(shown);
      });
    }

    test("every column of a replay's comparison can be reached", async ({ page }) => {
      await page.goto("/replays/rpl_00000000000000000000000000000001");
      const tables = page.locator("main table");
      await expect(tables).toHaveCount(2, { timeout: 15_000 });
      for (const table of await tables.all()) {
        // With the wheel, as a person would: a script can also scroll what is cut off for good.
        await table.scrollIntoViewIfNeeded();
        await table.hover();
        await page.mouse.wheel(1_000, 0);
        await expect(table.getByRole("columnheader").last()).toBeInViewport({ ratio: 0.99 });
      }
    });
  });
}
