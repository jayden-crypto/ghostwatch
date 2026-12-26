import { expect as baseExpect, test } from "@playwright/test";

/**
 * The control bar of a shared run against the mock (plan A5). The mock browser holds Dana's controller
 * seat, and she has control. The run starts with a pause requested; the mock's simulated SDK applies
 * each request at its next checkpoint, about a second later.
 */
const expect = baseExpect.configure({ timeout: 15_000 });

test("pause, resume and an instruction go through, shown only once confirmed", async ({ page }) => {
  await page.goto("/live");
  const control = page.getByRole("region", { name: "Run control" });
  await expect(control).toContainText("You have control.");

  // The requested pause lands at the agent's next checkpoint.
  await expect(page.getByTestId("control-note")).toContainText(/^Paused right before .+\. Resuming runs it\./);
  await expect(control.getByRole("button", { name: "Pause" })).toBeDisabled();

  await control.getByRole("button", { name: "Resume" }).click();
  await expect(control.getByRole("button", { name: "Pause" })).toBeEnabled();
  await expect(page.getByTestId("control-note")).toHaveCount(0);

  await control.getByLabel("Instruction for the agent").fill("Check the refund policy first");
  await control.getByRole("button", { name: "Send instruction" }).click();
  const instruction = control.getByTestId("instruction").filter({ hasText: "Check the refund policy first" });
  for (const stage of ["Sent", "Delivered", "Confirmed", "Read"]) {
    await expect(instruction.getByRole("listitem").filter({ hasText: stage })).toHaveAttribute("data-reached", "true");
  }

  await control.getByRole("button", { name: "Pause" }).click();
  await expect(page.getByTestId("control-note")).toContainText(/^Paused right before/);
  await expect(page.getByRole("region", { name: "The shared run" }).getByText("Paused", { exact: true })).toBeVisible();
});

test("the dashboard marks a tool the pause blocked, not as an ordinary failure", async ({ page }) => {
  await page.goto("/executions/exe_0000000000000000000000000000006b");
  const row = page.getByRole("tree", { name: "Execution steps" }).getByRole("treeitem").filter({ hasText: "send_digest" });
  await expect(row.getByTitle("Blocked by a pause")).toBeVisible();
  await expect(row.getByTitle("Failed", { exact: true })).toHaveCount(0);
});
