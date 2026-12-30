import { expect, test, type Page } from "@playwright/test";

/** Back to a long list: the reader comes back to the row they left from, as on a page that scrolls itself. */
const top = (page: Page) => page.locator("#main").evaluate((main) => main.scrollTop);

for (const [list, entry] of [
  ["/executions", "tbody a[href^='/executions/']"],
  ["/anomalies", "a[href^='/executions/']"],
] as const) {
  test(`Back returns to the same place in ${list}`, async ({ page }) => {
    await page.goto(list);
    const links = page.locator("#main").locator(entry);
    await expect(links.first()).toBeVisible({ timeout: 15_000 });
    await page.locator("#main").hover();
    await page.mouse.wheel(0, 400);
    await expect.poll(() => top(page)).toBe(400);

    // The first entry that is in the window now, opened by keyboard so that no click scrolls it into view.
    const index = await links.evaluateAll((all) => all.findIndex((link) => link.getBoundingClientRect().top > 200));
    await links.nth(index).evaluate((link: HTMLElement) => link.focus({ preventScroll: true }));
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/executions\/exe_/);
    await expect(page.getByRole("tablist", { name: "Execution views" })).toBeVisible();
    expect(await top(page)).toBe(0);

    await page.goBack();
    await expect(links.nth(index)).toBeVisible();
    await expect.poll(() => top(page)).toBe(400);

    // It gives way to the reader at once.
    await page.locator("#main").hover();
    await page.mouse.wheel(0, -300);
    await expect.poll(() => top(page)).toBe(100);
    await page.waitForTimeout(500);
    expect(await top(page)).toBe(100);
  });
}

test("a link to a list that was scrolled before starts at its top", async ({ page }) => {
  await page.goto("/executions");
  await expect(page.locator("#main tbody a").first()).toBeVisible({ timeout: 15_000 });
  await page.locator("#main").hover();
  await page.mouse.wheel(0, 400);
  await expect.poll(() => top(page)).toBe(400);
  const nav = page.getByRole("navigation").first();
  await nav.getByRole("link", { name: "Settings" }).click();
  await expect(page).toHaveURL(/\/settings/);
  await nav.getByRole("link", { name: "Executions" }).click();
  await expect(page.locator("#main tbody a").first()).toBeVisible();
  await page.waitForTimeout(500);
  expect(await top(page)).toBe(0);
});

test("Back to a list that was never scrolled shows its top, not the place of the page that was left", async ({ page }) => {
  await page.goto("/anomalies");
  await expect(page.locator("#main a[href^='/executions/']").first()).toBeVisible({ timeout: 15_000 });
  await page.getByRole("navigation").first().getByRole("link", { name: "Executions" }).click();
  await expect(page.locator("#main tbody a").first()).toBeVisible();
  await page.locator("#main").hover();
  await page.mouse.wheel(0, 400);
  await expect.poll(() => top(page)).toBe(400);
  await page.goBack();
  await expect(page).toHaveURL(/\/anomalies$/);
  await expect(page.locator("#main a[href^='/executions/']").first()).toBeAttached();
  await page.waitForTimeout(500);
  expect(await top(page)).toBe(0);
});

test("Back returns to the same place on a trace after a step was chosen", async ({ page }) => {
  // Choosing a step changes the address without a scroll. In this window the page itself scrolls to the steps.
  await page.setViewportSize({ width: 640, height: 360 });
  await page.goto("/executions/exe_0000000000000000000000000000000a");
  const step = page.getByRole("treeitem").nth(1);
  await expect(step).toBeAttached({ timeout: 15_000 });
  await page.mouse.move(400, 80);
  await page.mouse.wheel(0, 2_000);
  await expect(step).toBeInViewport({ ratio: 0.9 });
  await step.click();
  await expect(page).toHaveURL(/[?&]step=stp_/);
  const place = await top(page);
  expect(place).toBeGreaterThan(100);

  await page.getByRole("navigation").first().getByRole("link", { name: "Settings" }).evaluate((link: HTMLElement) => link.click());
  await expect(page).toHaveURL(/\/settings/);
  await page.goBack();
  await expect(step).toBeAttached();
  await expect.poll(() => top(page)).toBe(place);
});
