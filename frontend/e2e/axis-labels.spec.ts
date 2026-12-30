import { expect, test } from "@playwright/test";

for (const path of ["/executions/exe_0000000000000000000000000000000a", "/live"]) {
  test(`the times above the waterfall on ${path} stand in one line`, async ({ page }) => {
    await page.goto(path);
    const heading = page.getByText("Step", { exact: true }).first();
    await expect(heading).toBeVisible({ timeout: 15_000 });
    const axis = heading.locator("xpath=../following-sibling::div[1]");
    const middles = await axis.locator("span").evaluateAll((labels) =>
      labels.map((label) => {
        const { top, height } = label.getBoundingClientRect();
        return Math.round(top + height / 2);
      }),
    );
    expect(middles.length).toBeGreaterThan(2);
    expect(new Set(middles).size).toBe(1);
  });
}
