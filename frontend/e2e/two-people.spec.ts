/**
 * Several people on one shared run, each in a browser of their own, through the share-only server and a
 * gateway that holds one mock world (e2e/shared-gateway.ts). The rules are the mock's; what is tested is
 * that every page follows what the others do, and what a page says while the connection is gone.
 */
import { expect as baseExpect, test as base, type Browser, type BrowserContextOptions, type Page } from "@playwright/test";

import { fixtures } from "../mocks/fixtures";
import { TWO_PEOPLE_PORT } from "../playwright.config";
import { startGateway } from "./shared-gateway";

const expect = baseExpect.configure({ timeout: 15_000 });
const LINK = `http://127.0.0.1:${TWO_PEOPLE_PORT}/live?__gateway`;
const CONTROLLER = fixtures["share_links.create.controller"].token;
const VIEWER = fixtures["share_links.create.viewer"].token;




const test = base.extend<{ gateway: Awaited<ReturnType<typeof startGateway>> }>({
  gateway: async ({ browser }, provide) => {
    const gateway = await startGateway();
    await provide(gateway);
    // Playwright closes only the pages it opened itself. The others would go on polling and slow down the next tests.
    await Promise.all(browser.contexts().map((context) => context.close()));
    await gateway.down();
  },
});

// One gateway at a time: the share-only server knows one address.
test.describe.configure({ mode: "default" });

async function join(browser: Browser, name: string, token: string, options: BrowserContextOptions = {}): Promise<Page> {
  const context = await browser.newContext(options);
  const page = await context.newPage();
  await page.goto(`${LINK}#t=${token}`);
  await page.getByLabel("Your name").fill(name);
  await page.getByRole("button", { name: "Join" }).click();
  await expect(page.getByTestId("sync-badge")).toHaveAttribute("data-mode", "live");
  return page;
}

const control = (page: Page) => page.getByRole("region", { name: "Run control" });

const people = (page: Page) => page.getByTestId("people-here");

test("control passes from one person to another, and everybody sees it", async ({ browser, gateway }) => {
  void gateway;
  const ann = await join(browser, "Ann", CONTROLLER);
  const ben = await join(browser, "Ben", CONTROLLER);
  const vera = await join(browser, "Vera", VIEWER);
  await expect(people(vera)).toContainText("Ann");
  await expect(people(vera)).toContainText("Ben");

  // The seeded run is Dana's, who isn't here: Ann may take control.
  await control(ann).getByRole("button", { name: "Take control" }).click();
  await expect(control(ann)).toContainText("You have control.");
  await expect(control(vera)).toContainText("Ann (name not verified) has control.");
  await expect(control(ben)).toContainText("Ann (name not verified) has control.");
  await expect(control(ben).getByRole("button", { name: "Resume" })).toHaveCount(0);

  // Ann is here, so Ben can only ask, and she hands it over.
  await control(ben).getByRole("button", { name: "Ask for control" }).click();
  await expect(control(ben)).toContainText("You asked for control.");
  await control(ann).getByRole("button", { name: "Hand off to Ben" }).click();
  await expect(control(ben)).toContainText("You have control.");
  await expect(control(ann)).toContainText("Ben (name not verified) has control.");
  await expect(control(ann).getByRole("button", { name: "Resume" })).toHaveCount(0);

  // What Ben does reaches the other two.
  await control(ben).getByLabel("Instruction for the agent").fill("Look at the invoice first");
  await control(ben).getByRole("button", { name: "Send instruction" }).click();
  await control(ben).getByRole("button", { name: "Resume" }).click();
  for (const page of [ann, vera]) {
    await expect(control(page).getByTestId("instruction").filter({ hasText: "Look at the invoice first" })).toContainText("From Ben");
    await expect(page.getByTestId("control-change").filter({ hasText: "Ben" })).toHaveCount(1);
    await expect(page.getByTestId("control-note")).toHaveCount(0); // no longer held
  }
  await expect(control(vera).getByRole("button")).toHaveCount(0);
});

test("without an answer from the server a page says so, and catches up afterwards", async ({ browser, gateway }) => {
  test.setTimeout(60_000);
  const ann = await join(browser, "Ann", CONTROLLER);
  await control(ann).getByRole("button", { name: "Take control" }).click();
  await expect(ann.getByTestId("control-note")).toContainText(/^Paused right before/);
  const badge = ann.getByTestId("sync-badge");
  const warning = ann.getByText("what you see here may be out of date");
  await expect(warning).toHaveCount(0);

  await gateway.down();
  await expect(badge).toHaveAttribute("data-mode", "offline");
  await expect(warning).toBeVisible();
  // A click that gets no answer isn't shown as done.
  await control(ann).getByRole("button", { name: "Resume" }).click();
  await expect(control(ann)).toContainText("No answer from the server");
  await expect(ann.getByTestId("control-note")).toContainText(/^Paused right before/);

  await gateway.up();
  await expect(badge).toHaveAttribute("data-mode", /polling|live/);
  await expect(warning).toHaveCount(0);
  // Somebody who joins now sees Ann, and Ann sees them.
  const ben = await join(browser, "Ben", CONTROLLER);
  await expect(people(ben)).toContainText("Ann");
  await expect(people(ann)).toContainText("Ben");
  await control(ann).getByRole("button", { name: "Resume" }).click();
  await expect(control(ann).getByRole("button", { name: "Pause" })).toBeEnabled();
  await expect(control(ben).getByText("Ann (name not verified) has control.")).toBeVisible();
});

test("a page whose own network is gone says so at once, and catches up when it is back", async ({ browser, gateway }) => {
  void gateway;
  const ann = await join(browser, "Ann", CONTROLLER);
  const badge = ann.getByTestId("sync-badge");
  await ann.context().setOffline(true);
  await expect(badge).toHaveAttribute("data-mode", "offline", { timeout: 5_000 });
  await expect(ann.getByText("what you see here may be out of date")).toBeVisible();
  // Meanwhile somebody else takes control.
  const ben = await join(browser, "Ben", CONTROLLER);
  await control(ben).getByRole("button", { name: "Take control" }).click();
  await expect(control(ben)).toContainText("You have control.");
  await ann.context().setOffline(false);
  await expect(badge).toHaveAttribute("data-mode", "live", { timeout: 5_000 });
  await expect(control(ann)).toContainText("Ben (name not verified) has control.");
});

test("a lost answer to Take control isn't a question any more once the page shows who has control", async ({ browser, gateway }) => {
  void gateway;
  const ann = await join(browser, "Ann", CONTROLLER);
  await ann.route("**/share/control/request", async (route) => {
    await route.fetch();
    await route.abort();
  });
  await control(ann).getByRole("button", { name: "Take control" }).click();
  await expect(control(ann)).toContainText("You have control.");
  await expect(control(ann)).not.toContainText("may or may not have arrived");
});

test("a link that is revoked signs out only the people who came through it", async ({ browser, gateway }) => {
  const ann = await join(browser, "Ann", CONTROLLER);
  const vera = await join(browser, "Vera", VIEWER);
  const { execution_id, id } = fixtures["share_links.create.viewer"].link;
  await gateway.dashboard.revokeShareLink(execution_id, id);
  await expect(vera.getByTestId("sync-badge")).toHaveAttribute("data-mode", "revoked");
  await expect(vera.getByText("This link was revoked or has expired")).toBeVisible();
  await expect(ann.getByTestId("sync-badge")).toHaveAttribute("data-mode", "live");
  await expect(people(ann)).not.toContainText("Vera");
});

test("the longest names stay on a phone's screen, wherever they are shown", async ({ browser, gateway }) => {
  void gateway;
  const phone = { viewport: { width: 375, height: 667 }, hasTouch: true, isMobile: true };
  const ann = await join(browser, "A".repeat(40), CONTROLLER, phone);
  await control(ann).getByRole("button", { name: "Take control" }).tap();
  await expect(control(ann)).toContainText("You have control.");
  const ben = await join(browser, "B".repeat(40), CONTROLLER, phone);
  await control(ben).getByRole("button", { name: "Ask for control" }).tap();
  await expect(control(ben)).toContainText("You asked for control.");
  await expect(ann.getByTestId("control-request")).toBeVisible();

  for (const page of [ann, ben]) {
    // The page clips what is too wide, so nothing scrolls sideways: look at the names and buttons themselves.
    const cut = await page.locator("main bdi, main button").evaluateAll((all) =>
      all.filter((one) => !one.closest(".sr-only") && one.getBoundingClientRect().right > window.innerWidth).map((one) => one.textContent),
    );
    expect(cut).toEqual([]);
  }
  await ann.getByRole("button", { name: /^Hand off to B+$/ }).tap();
  await expect(control(ben)).toContainText("You have control.");
});
