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

// The dashboard itself isn't made for phones: beside its sidebar, one leaves the steps no height. A narrow window does.
test("so does one on the trace page in a narrow window", async ({ page }) => {
  await page.setViewportSize({ width: 600, height: 900 });
  await page.goto("/executions/exe_0000000000000000000000000000000a");
  await opensOverTheSteps(page);
});
