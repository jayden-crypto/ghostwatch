import { expect as baseExpect, test, type Page } from "@playwright/test";

/** A step's details on a phone: they cover the list of steps, since there is no room beside it. */
const expect = baseExpect.configure({ timeout: 15_000 });

test.use({ viewport: { width: 375, height: 667 }, hasTouch: true, isMobile: true });

async function opensOverTheSteps(page: Page) {
  const tree = page.getByRole("tree", { name: "Execution steps" });
  await tree.getByRole("treeitem").first().tap();
  const inspector = page.getByTestId("step-inspector");
  await expect(inspector).toBeVisible();

  const box = (await inspector.boundingBox())!;
  const steps = (await page.getByTestId("waterfall").boundingBox())!;
  expect(box.x).toBeLessThanOrEqual(steps.x);
  expect(box.width).toBeGreaterThanOrEqual(steps.width);
  await expect(page.getByRole("separator", { name: "Resize step inspector" })).toBeHidden();
  // The last tab used to start at the right edge of the screen.
  await inspector.getByRole("tab", { name: "Metadata" }).tap();
  await expect(inspector.getByRole("tab", { name: "Metadata" })).toBeInViewport({ ratio: 1 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);

  await inspector.getByRole("button", { name: "Close step inspector" }).tap();
  await expect(inspector).toHaveCount(0);
  await expect(tree.getByRole("treeitem").first()).toBeVisible();
}

test("a step of a shared run opens over the list and closes again", async ({ page }) => {
  await page.goto("/live");
  await opensOverTheSteps(page);
});

// On a phone the trace page leaves the steps little height. A narrow window does.
test("so does one on the trace page in a narrow window", async ({ page }) => {
  await page.setViewportSize({ width: 600, height: 900 });
  await page.goto("/executions/exe_0000000000000000000000000000000a");
  await opensOverTheSteps(page);
});

for (const path of ["/", "/control-room", "/executions", "/agents", "/connect", "/settings"]) {
  test(`${path} uses the phone's width and doesn't scroll sideways`, async ({ page }) => {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.locator('main [data-slot="skeleton"]')).toHaveCount(0);
    const [main, needed] = await page.locator("main").evaluate((element) => [element.clientWidth, element.scrollWidth]);
    expect(main).toBeGreaterThan(350);
    expect(needed).toBeLessThanOrEqual(main);
    const width = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(width).toBeLessThanOrEqual(375);
    // The menu is a row that scrolls: its last page can be reached.
    const last = page.getByRole("navigation", { name: "Main" }).getByRole("link").last();
    await last.scrollIntoViewIfNeeded();
    await expect(last).toBeInViewport({ ratio: 0.99 });
  });
}
