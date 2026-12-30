import { expect as baseExpect, test } from "@playwright/test";

/** A run Ghostwatch timed out whose agent reported back later, and a run flagged while it runs (RA4), in mock mode. */
const expect = baseExpect.configure({ timeout: 15_000 });

test("marks the steps that arrived after the timeout, and says what stays as it was", async ({ page }) => {
  await page.goto("/executions/exe_0000000000000000000000000000004e");
  const note = page.getByRole("region", { name: "After the timeout" });
  await expect(note).toContainText("received 2 more events from the agent");
  await expect(note).toContainText("tokens and cost are those at the timeout");

  const row = (name: string) => page.getByRole("treeitem").filter({ hasText: name });
  await expect(row("fetch_tickets").getByText("late", { exact: true })).toBeVisible();
  await expect(row("summarize").getByText("late", { exact: true })).toBeVisible();
  await expect(row("load_schedule")).toBeVisible();
  await expect(row("load_schedule").getByText("late", { exact: true })).toHaveCount(0);

  // The run is over: how long a step without an end took isn't known, and it isn't still counting.
  await expect(row("summarize")).toContainText("no end reported");

  await row("summarize").click();
  await expect(page.getByTestId("step-inspector")).toContainText("Ghostwatch first heard of this step after it had timed the run out.");
});

test("a run is flagged while it is still running", async ({ page }) => {
  await page.goto("/executions/exe_0000000000000000000000000000004c");
  const strip = page.getByRole("region", { name: "Anomalies on this execution" });
  await expect(strip).toContainText("Raised while the run is still going.");
  await expect(strip.getByRole("button", { name: /retrieve_kb repeated 10 times/ })).toBeVisible();
});
