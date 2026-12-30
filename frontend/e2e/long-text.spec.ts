import { expect, test, type Locator, type Page } from "@playwright/test";

/**
 * Names, errors and URLs from an agent can be one long word. The sample data has none, so these tests put one
 * into the text that is already on the page.
 */
const WORD = "x".repeat(400);

/** Appends the word to the element's text, without a space before it. */
const lengthen = (element: Locator) => element.evaluate((node, word) => void node.append(word), WORD);

/** How far the element's text leaves its box. Fractions of a pixel are rounded up, so 1 is still inside. */
const outside = (element: Locator) => element.evaluate((node) => node.scrollWidth - node.clientWidth);

const tooWide = (page: Page) => page.locator("main").evaluate((main) => main.scrollWidth - main.clientWidth);

test("a long agent name on a trace stays clear of the buttons", async ({ page }) => {
  await page.goto("/executions/exe_0000000000000000000000000000000a");
  const name = page.getByRole("heading", { level: 1 }).getByRole("link");
  await expect(name).toBeVisible({ timeout: 15_000 });
  await lengthen(name);
  const share = await page.getByRole("button", { name: "Share" }).boundingBox();
  const heading = await name.evaluate((node) => {
    const range = document.createRange();
    range.selectNodeContents(node);
    return range.getBoundingClientRect().right;
  });
  expect(heading).toBeLessThan(share!.x);
  expect(await tooWide(page)).toBe(0);
});

test("a long word in an error or a finding stays on the investigation page", async ({ page }) => {
  await page.goto("/investigations/exe_0000000000000000000000000000000a");
  const error = page.locator("main code").filter({ hasText: /^KeyError: / }).first();
  await expect(error).toBeVisible({ timeout: 15_000 });
  await lengthen(error);
  expect(await tooWide(page)).toBe(0);
  const cause = page.getByText(/failed because the key 'results' was missing/).first();
  await lengthen(cause);
  expect(await outside(cause)).toBeLessThanOrEqual(1);
  expect(await tooWide(page)).toBe(0);
});

test("a long tool name stays in the control box of a shared run on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/live");
  const paused = page.getByText(/^Paused right before/).first();
  await expect(paused).toBeVisible({ timeout: 15_000 });
  await lengthen(paused);
  expect(await outside(paused)).toBeLessThanOrEqual(1);
});
