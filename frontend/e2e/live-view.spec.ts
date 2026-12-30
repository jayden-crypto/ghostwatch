import { expect as baseExpect, test } from "@playwright/test";

/**
 * The live view of a shared run against the mock (plan A4). The mock browser starts with Dana's
 * controller seat, so /live shows the run at once. `?__stream=fail` makes every stream fail to open.
 */
const expect = baseExpect.configure({ timeout: 15_000 });

test("shows the shared run with the stream live", async ({ page }) => {
  await page.goto("/live");
  await expect(page.getByTestId("sync-badge")).toHaveAttribute("data-mode", "live");
  await expect(page.getByRole("region", { name: "The shared run" })).toBeVisible();
  await expect(page.getByRole("tree", { name: "Execution steps" }).getByRole("treeitem").first()).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0); // no dashboard sidebar
  // Its own heartbeat makes this browser (Dana, in control of the mock run) the one person here.
  await expect(page.getByTestId("people-here")).toHaveText("Here now (names not verified): you (have control)");
  await page.getByRole("tree", { name: "Execution steps" }).getByRole("treeitem").first().click();
  await expect(page.getByRole("tab", { name: "Overview" })).toBeVisible();
});

test("falls back to polling when the stream will not open", async ({ page }) => {
  await page.goto("/live?__stream=fail");
  await expect(page.getByTestId("sync-badge")).toHaveAttribute("data-mode", "polling");
  await expect(page.getByTestId("sync-badge")).toHaveText("Polling");
  await expect(page.getByRole("tree", { name: "Execution steps" }).getByRole("treeitem").first()).toBeVisible();
});

test("the steps can be reached, opened and closed with the keyboard alone", async ({ page }) => {
  await page.goto("/live");
  const tree = page.getByRole("tree", { name: "Execution steps" });
  const rows = tree.getByRole("treeitem");
  await expect(rows.first()).toBeVisible();
  for (let presses = 0; presses < 30 && !(await tree.evaluate((element) => element === document.activeElement)); presses++) await page.keyboard.press("Tab");
  await expect(tree).toBeFocused();

  await page.keyboard.press("ArrowDown");
  await expect(tree).toHaveAttribute("aria-activedescendant", (await rows.first().getAttribute("id"))!);
  await expect(page.getByTestId("step-inspector")).toHaveCount(0);
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("step-inspector")).toHaveAccessibleName(/^Step /);
  await expect(rows.first()).toHaveAttribute("aria-selected", "true");

  // The inspector follows the cursor, and the tree keeps the focus.
  await page.keyboard.press("ArrowDown");
  await expect(rows.nth(1)).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("step-inspector")).toHaveCount(0);
  await expect(tree).toBeFocused();
});
