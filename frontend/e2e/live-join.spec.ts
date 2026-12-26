import { readFileSync } from "node:fs";
import { join } from "node:path";

import { expect as baseExpect, test } from "@playwright/test";

import type { ShareLinkCreated } from "../lib/api/types";

/**
 * The /live join page against the mock (plan A2). The mock browser starts with Dana's seat on the
 * controller link of exe_…4a, so a viewer link joins as somebody new.
 */
const expect = baseExpect.configure({ timeout: 15_000 });
const viewer = JSON.parse(
  readFileSync(join(__dirname, "..", "..", "contract", "fixtures", "share_links.create.viewer.json"), "utf8"),
) as ShareLinkCreated;

test("joins with a viewer link, then drops the token from the address", async ({ page }) => {
  await page.goto(viewer.join_path);
  await expect(page.getByTestId("mode-badge")).toHaveText("MOCK DATA");
  await expect(page.getByRole("navigation")).toHaveCount(0); // no dashboard sidebar
  const name = page.getByRole("textbox", { name: "Your name" });
  await expect(name).toHaveValue("Dana"); // this browser already has a seat
  await expect(page.getByRole("note")).toContainText("You have a controller seat in this browser, as Dana.");
  await name.fill("Sam");
  await page.getByRole("button", { name: "Join" }).click();
  await expect(page.getByText(/You joined as/)).toHaveText("You joined as Sam (name not verified), with a viewer link.");
  expect(new URL(page.url()).hash).toBe("");
  await page.reload();
  await expect(page.getByText(/You joined as/)).toContainText("Dana"); // the mock world is rebuilt on load
});

test("without a token it shows the seat this browser has", async ({ page }) => {
  await page.goto("/live");
  await expect(page.getByText(/You joined as/)).toHaveText("You joined as Dana (name not verified), with a controller link.");
  await expect(page).toHaveTitle("Live run · Ghostwatch");
});
