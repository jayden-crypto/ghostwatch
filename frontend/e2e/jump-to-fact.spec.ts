import { expect, test, type Page } from "@playwright/test";

/** From a hypothesis to the fact it cites, by keyboard: the reader has to arrive there, not only the page. */
const REPORT = "/investigations/exe_0000000000000000000000000000000a";

async function openFact(page: Page) {
  await page.goto(REPORT);
  const chip = page.getByRole("button", { name: /^Supporting fact / }).first();
  await expect(chip).toBeVisible({ timeout: 15_000 });
  const id = (await chip.textContent())!.trim();
  await chip.focus();
  // Every call of scrollIntoView from here on, with what it was asked for.
  await page.evaluate(() => {
    const calls: unknown[] = [];
    const real = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (options) {
      calls.push(typeof options === "object" ? options.behavior : undefined);
      return real.call(this, options);
    };
    Object.assign(window, { scrollCalls: calls });
  });
  await page.keyboard.press("Enter");
  return { fact: page.locator(`#fact-${id}`) };
}
const behaviours = (page: Page) => page.evaluate(() => (window as unknown as { scrollCalls: unknown[] }).scrollCalls);

test("the keyboard goes along to the fact, and the next Tab goes on from there", async ({ page }) => {
  const { fact } = await openFact(page);
  await expect(fact).toBeFocused();
  await page.keyboard.press("Tab");
  expect(await fact.evaluate((node) => node.contains(document.activeElement) || (node.compareDocumentPosition(document.activeElement!) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0)).toBe(true);
  expect(await behaviours(page)).toEqual(["smooth"]);
});

test.describe("with less motion", () => {
  test.use({ contextOptions: { reducedMotion: "reduce" } });

  test("the page jumps instead of gliding, and the fact is marked without a fade", async ({ page }) => {
    const { fact } = await openFact(page);
    await expect(fact).toBeFocused();
    expect.soft(await behaviours(page)).toEqual(["auto"]);
    await page.waitForTimeout(300);
    expect(await fact.locator(".row-flash").evaluate((node) => getComputedStyle(node).opacity)).toBe("1");
  });
});
