import { readFileSync } from "node:fs";

import type axe from "axe-core";
import { expect as baseExpect, test, type Page } from "@playwright/test";

/** A shared run whose agent names its steps (`?__cards`): cards, the step a pause holds, and the switch to the timeline. */
const expect = baseExpect.configure({ timeout: 15_000 });
const AXE = readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");

async function expectNoFaults(page: Page) {
  await page.evaluate(AXE);
  const faults = await page.evaluate(async () => {
    const { violations } = await (window as unknown as { axe: typeof axe }).axe.run(document, {
      runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"],
    });
    return violations.map(({ id, nodes }) => ({ id, first: nodes[0].html.slice(0, 200) }));
  });
  expect(faults).toEqual([]);
}

for (const [where, width, height] of [["a laptop", 1280, 720], ["a phone", 375, 667]] as const) {
  test(`cards on ${where}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.goto("/live?__cards");
    const cards = page.getByTestId("step-card");
    await expect(cards).toHaveCount(3);
    await expect(page.getByTestId("control-note")).toContainText(/^Paused right before/);
    await expect(cards.nth(2).getByTestId("held-step")).toBeInViewport({ ratio: 1 });

    await cards.first().getByRole("button").first().click();
    await expect(cards.first().getByText("draft_reply")).toBeVisible();
    await expectNoFaults(page);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

    await page.getByRole("button", { name: "Timeline" }).click();
    await expect(page.getByTestId("waterfall")).toBeVisible();
    await expect(page.getByText("Invoice is missing")).toBeVisible();
    await expectNoFaults(page);
  });
}
