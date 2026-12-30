import { expect, test } from "@playwright/test";

/** The text spacing that a reader must be able to set without losing anything (WCAG 1.4.12). */
const SPACING = "* { line-height: 1.5 !important; letter-spacing: 0.12em !important; word-spacing: 0.16em !important } p { margin-bottom: 2em !important }";

test("the agent health list keeps every line in its own row with wider text spacing", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/");
  const rows = page.getByRole("listitem").filter({ has: page.locator('a[href^="/agents/agt_"]') }).filter({ hasText: "success" });
  await expect(rows.first()).toBeVisible({ timeout: 15_000 });
  expect(await rows.count()).toBeGreaterThan(1);
  for (const row of await rows.all()) expect((await row.boundingBox())!.height).toBe(44);

  await page.addStyleTag({ content: SPACING });
  for (const row of await rows.all()) {
    const lost = await row.evaluate((element) => {
      const box = element.getBoundingClientRect();
      return [...element.querySelectorAll<HTMLElement>("a, p")]
        .filter((line) => {
          const { top, bottom } = line.getBoundingClientRect();
          return top < box.top || bottom > box.bottom || line.scrollWidth > line.clientWidth + 1;
        })
        .map((line) => line.textContent);
    });
    expect(lost).toEqual([]);
  }
});
