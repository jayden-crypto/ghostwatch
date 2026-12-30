import { expect as baseExpect, test } from "@playwright/test";

/**
 * The audit timeline (plan A6) against the mock: who paused, resumed or instructed a shared run, and
 * the event that confirmed each, on the dashboard and on /live.
 */
const expect = baseExpect.configure({ timeout: 15_000 });

// A finished controllable run seeded from mocks/sample-data (interventions.list.finished).
const finished = "/executions/exe_0000000000000000000000000000006b";

test("the dashboard's control tab links each confirmation to its raw event", async ({ page }) => {
  await page.goto(`${finished}?tab=control`);
  const history = page.getByRole("tabpanel");
  await expect(history.getByTestId("audit-row")).toHaveCount(6);
  await expect(history.getByTestId("audit-row").first()).toContainText("Not confirmed: a resume replaced this pause before it took effect.");

  await history.getByRole("link", { name: "event 12" }).click();
  await expect(page).toHaveURL(/[?&]tab=events/);
  const focused = page.getByRole("button", { name: "Hide payload of event 12" });
  await expect(focused).toBeVisible();
  await expect(page.getByRole("tab", { name: /Raw events/ })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-type="control.paused"]').first()).toHaveText("Agent held (pause)");
});

test("an investigation of a shared run says what people did, and links back to the control tab", async ({ page }) => {
  await page.goto(`${finished}?tab=investigation`);
  await page.getByRole("button", { name: "Investigate", exact: true }).click();
  const facts = page.getByRole("region", { name: /^Facts/ });
  await expect(facts).toContainText('"Priya" (name not verified) sent the agent an instruction. The agent confirmed it and read it.');
  await facts.getByRole("link", { name: "Open who did what" }).first().click();
  await expect(page).toHaveURL(/[?&]tab=control/);
  await expect(page.getByRole("tabpanel").getByTestId("audit-row")).toHaveCount(6);
});

test("a run that is not controllable has no control tab", async ({ page }) => {
  await page.goto("/executions/exe_00000000000000000000000000000008");
  await expect(page.getByRole("tab", { name: /Raw events/ })).toBeVisible();
  await expect(page.getByRole("tab", { name: /Control/ })).toHaveCount(0);
});

test("/live shows who did what, once the agent confirms it", async ({ page }) => {
  await page.goto("/live");
  const control = page.getByRole("region", { name: "Run control" });
  await expect(control).toContainText("You have control.");
  await expect(page.getByTestId("control-note")).toContainText(/^Paused right before/);

  const history = page.getByRole("region", { name: "Who did what" });
  const pause = history.getByTestId("audit-row").filter({ hasText: /^Pause/ }).last();
  await expect(pause).toContainText(/Confirmed by event \d+/);
  await expect(pause).toContainText("(name not verified)");
  // /live has no events view, so the number is plain text.
  await expect(history.getByRole("link")).toHaveCount(0);
});
