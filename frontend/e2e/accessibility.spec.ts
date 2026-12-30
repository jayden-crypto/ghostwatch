/**
 * axe on every page of the dashboard and the shared run, with the tabs of a trace and its dialogs. It finds
 * what a program can find (names, roles, contrast, target sizes), not whether a page makes sense by ear.
 */
import { readFileSync } from "node:fs";

import type axe from "axe-core";
import { expect, test, type Page } from "@playwright/test";

const AXE = readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const RUN = "/executions/exe_0000000000000000000000000000000a";
const RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"];

async function expectNoFaults(page: Page, where: string) {
  await expect(page.locator('main [data-slot="skeleton"]')).toHaveCount(0, { timeout: 15_000 });
  // A colour halfway through a fade is not the one people read. Spinners never end, so they are left out.
  await page.evaluate(() =>
    Promise.allSettled(document.getAnimations().filter((one) => Number.isFinite(one.effect?.getComputedTiming().endTime)).map((one) => one.finished)),
  );
  await page.evaluate(AXE);
  const faults = await page.evaluate(async (rules) => {
    const { violations } = await (window as unknown as { axe: typeof axe }).axe.run(document, { runOnly: rules });
    return violations.map(({ id, nodes }) => ({ id, count: nodes.length, first: nodes[0].html.slice(0, 200) }));
  }, RULES);
  expect(faults, where).toEqual([]);
}

for (const [path, ready] of [
  ["/", "Overview"],
  ["/control-room", "Control room"],
  ["/connect", "Connect an agent"],
  ["/executions", "Executions"],
  ["/traces", "Traces"],
  ["/agents", "Agents"],
  ["/agents/agt_00000000000000000000000000000001", null],
  ["/anomalies", "Anomalies"],
  ["/investigations", "Investigations"],
  ["/investigations/exe_0000000000000000000000000000000a", null],
  ["/replays", "Replays"],
  ["/replays/rpl_00000000000000000000000000000001", null],
  ["/settings", "Settings"],
  ["/live", null],
  ["/live?__cards", null],
] as const) {
  test(`no faults on ${path}`, async ({ page }) => {
    await page.goto(path);
    await expect(ready ? page.getByRole("heading", { level: 1, name: ready }) : page.getByRole("heading").first()).toBeVisible({ timeout: 15_000 });
    await expectNoFaults(page, path);
  });
}

test("no faults in the tabs of a trace, in a step's details and in the dialogs", async ({ page }) => {
  await page.goto(RUN);
  const tabs = page.getByRole("tablist").first().getByRole("tab");
  await expect(tabs.first()).toBeVisible({ timeout: 15_000 });
  for (let index = (await tabs.count()) - 1; index >= 0; index--) {
    await tabs.nth(index).click();
    await expectNoFaults(page, `tab ${await tabs.nth(index).innerText()}`);
  }
  await page.getByRole("treeitem").first().click();
  await expect(page.getByTestId("step-inspector")).toBeVisible();
  await expectNoFaults(page, "a step's details");
  for (const name of ["Share", "Replay"]) {
    await page.getByRole("button", { name, exact: true }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await expectNoFaults(page, `the ${name} dialog`);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
  }
});
