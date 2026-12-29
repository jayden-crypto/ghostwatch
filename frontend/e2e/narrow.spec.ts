import { expect, test } from "@playwright/test";

/**
 * A narrow window, such as a laptop zoomed in to 250%: the buttons beside a page's title go below it. They
 * used to push it together until nothing was left of it. The totals keep all their digits, which
 * four columns had no room for.
 */
test.use({ viewport: { width: 480, height: 800 } });

for (const path of [
  "/",
  "/executions",
  "/agents",
  "/agents/agt_00000000000000000000000000000001",
  "/anomalies",
  "/investigations",
  "/investigations/exe_0000000000000000000000000000000a",
  "/replays",
  "/replays/rpl_00000000000000000000000000000001",
]) {
  test(`the title of ${path} has room for its words`, async ({ page }) => {
    await page.goto(path);
    const title = page.getByRole("heading", { level: 1 });
    await expect(title).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('main [data-slot="skeleton"]')).toHaveCount(0, { timeout: 15_000 });
    const [shown, needed] = await title.evaluate((element) => [element.clientWidth, element.scrollWidth]);
    expect(shown).toBeGreaterThanOrEqual(needed);
  });
}

for (const path of ["/", "/agents/agt_00000000000000000000000000000001"]) {
  test(`the totals of ${path} aren't cut off`, async ({ page }) => {
    await page.goto(path);
    const totals = page.getByRole("region", { name: /totals/i }).locator(".num.text-xl");
    await expect(totals).toHaveCount(8, { timeout: 15_000 });
    for (const width of [560, 640, 820]) {
      await page.setViewportSize({ width, height: 800 });
      const cut = await totals.evaluateAll((all) => all.filter((one) => one.scrollWidth > one.clientWidth).map((one) => one.textContent));
      expect(cut, `at ${width} px`).toEqual([]);
    }
  });
}
