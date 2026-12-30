import { expect as baseExpect, test, type Page } from "@playwright/test";

/** The layout of a shared run: what stands where, and that everything stays within the window. */
const expect = baseExpect.configure({ timeout: 15_000 });

const box = async (page: Page, testId: string) => (await page.getByTestId(testId).boundingBox())!;

test("people stand left of the steps, and the control box is on screen below them", async ({ page }) => {
  await page.goto("/live");
  await expect(page.getByTestId("control-note")).toContainText(/^Paused right before/);
  const [people, steps] = [await box(page, "people-here"), await box(page, "waterfall")];
  const control = (await page.getByRole("region", { name: "Run control" }).boundingBox())!;
  expect(people.x + people.width).toBeLessThanOrEqual(steps.x);
  expect(steps.y + steps.height).toBeLessThanOrEqual(control.y);
  expect(control.y + control.height).toBeLessThanOrEqual(page.viewportSize()!.height);
  await expect(page.getByRole("button", { name: "People" })).toBeHidden();
  await expect(page.getByRole("region", { name: "Who did what" })).toBeVisible();
});

test("on a phone two buttons switch between the steps and the people, and the control box stays", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 667 });
  await page.goto("/live");
  const control = page.getByRole("region", { name: "Run control" });
  await expect(control.getByRole("button", { name: "Resume" })).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole("treeitem").first()).toBeInViewport({ ratio: 0.9 }); // the list may be a little wider than the phone
  await expect(page.getByTestId("people-here")).toBeHidden();

  await page.getByRole("button", { name: "People" }).click();
  await expect(page.getByTestId("people-here")).toBeInViewport({ ratio: 1 });
  await expect(page.getByTestId("waterfall")).toBeHidden();
  await expect(control.getByRole("button", { name: "Resume" })).toBeInViewport({ ratio: 1 });

  await page.getByRole("button", { name: "Steps" }).click();
  await expect(page.getByRole("treeitem").first()).toBeInViewport({ ratio: 0.9 });
});
