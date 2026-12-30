import { expect as baseExpect, test, type Locator } from "@playwright/test";

/**
 * Windows high-contrast mode ("forced colours") replaces every background colour and removes every shadow, so
 * whatever is only one of those has to be drawn with the system's own colours.
 */
const expect = baseExpect.configure({ timeout: 15_000 });
const RUN = "/executions/exe_0000000000000000000000000000000a";

test.use({ contextOptions: { forcedColors: "active", reducedMotion: "reduce" }, colorScheme: "dark", viewport: { width: 1280, height: 800 } });

/** A picture of the element, to tell whether it changed. */
const look = async (locator: Locator) => (await locator.screenshot()).toString("base64");

test("the waterfall shows its bars and the selected step", async ({ page }) => {
  await page.goto(RUN);
  const row = page.getByRole("treeitem", { name: /web_search/ });
  const bar = row.locator("[data-bar]");
  await expect(bar).toBeVisible();
  const [painted, canvas] = await bar.evaluate((element) => [getComputedStyle(element).backgroundColor, getComputedStyle(document.body).backgroundColor]);
  expect(painted).not.toBe(canvas);
  const before = await look(row);
  await row.click();
  await expect(row).toHaveAttribute("aria-selected", "true");
  await page.mouse.move(5, 790);
  await expect(row).toHaveCSS("outline-style", "solid");
  expect(await look(row)).not.toBe(before);
});

test("the chosen tab, page, filter and time window stand out", async ({ page }) => {
  await page.goto(RUN);
  const tabs = page.getByRole("tablist", { name: "Execution views" });
  const border = (name: RegExp) => tabs.getByRole("tab", { name }).evaluate((tab) => getComputedStyle(tab).borderBottomWidth);
  await expect(tabs).toBeVisible();
  expect([await border(/Waterfall/), await border(/Raw events/)]).toEqual(["2px", "0px"]);

  const background = (locator: Locator) => locator.evaluate((element) => getComputedStyle(element).backgroundColor);
  await page.goto("/");
  const window7 = page.getByRole("button", { name: "7d", exact: true });
  await expect(window7).toHaveAttribute("aria-pressed", "true");
  expect(await background(window7)).not.toBe(await background(page.getByRole("button", { name: "24h", exact: true })));
  const nav = page.getByRole("navigation").first();
  expect(await background(nav.getByRole("link", { name: "Overview" }))).not.toBe(await background(nav.getByRole("link", { name: "Agents" })));
});

test("the replay dialog shows which mode is chosen", async ({ page }) => {
  await page.goto(RUN);
  await page.getByRole("button", { name: "Replay", exact: true }).click();
  const card = (name: RegExp) => page.getByRole("dialog").locator("label").filter({ hasText: name });
  await expect(card(/^Sandbox/)).toHaveCSS("outline-style", "solid");
  await expect(card(/^Live/)).toHaveCSS("outline-style", "none");
  await card(/^Live/).click();
  await expect(card(/^Live/)).toHaveCSS("outline-style", "solid");
  await expect(card(/^Sandbox/)).toHaveCSS("outline-style", "none");
});

test("keyboard focus is outlined", async ({ page }) => {
  await page.goto("/executions");
  await expect(page.getByRole("row").nth(1)).toBeVisible();
  const search = page.getByRole("searchbox");
  await search.focus();
  await expect(search).toHaveCSS("outline-style", "solid");
});
