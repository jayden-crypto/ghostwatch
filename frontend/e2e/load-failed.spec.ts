import { readFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test, type Browser, type Page } from "@playwright/test";

import type { Agent } from "../lib/api/types";

/**
 * A page that can't finish loading says so (lib/load-watch.ts), instead of showing its loading state for
 * ever. Requests are blocked or delayed here the way they fail for real: a page script, or the page's
 * `?_rsc=` request. Nothing reloads by itself.
 */
const agent = JSON.parse(
  readFileSync(join(__dirname, "..", "mocks", "sample-data", "agents.get.research-assistant.json"), "utf8"),
) as Agent;
// Finding the page's own scripts loads two pages first, and a server that has just started serves scripts
// slowly (seen on 2026-12-26: up to 25 s for both), so these tests get more time than the default 30 s.
test.describe.configure({ timeout: 90_000 });

const agentPath = `/agents/${agent.id}`;
const notice = (page: Page) => page.getByRole("alert").filter({ hasText: "This page didn't load." });

const chunksOf = async (browser: Browser, path: string) => {
  const context = await browser.newContext();
  const page = await context.newPage();
  const seen = new Set<string>();
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname.startsWith("/_next/static/chunks/") && url.pathname.endsWith(".js")) seen.add(url.pathname);
  });
  await page.goto(path);
  // The network can be idle before a slow page asks for its data's script. That script then looked like the agent
  // page's own, and the test blocked it for the list as well (2026-12-30, 1 of 3 runs with 8 workers).
  await expect(page.locator("main")).toContainText(agent.name, { timeout: 30_000 });
  await page.waitForLoadState("networkidle");
  await context.close();
  return seen;
};

/** The agent page's own scripts: the ones a list page doesn't load. Their names change with every build. */
const ownChunks = async (browser: Browser) => {
  const [own, list] = await Promise.all([chunksOf(browser, agentPath), chunksOf(browser, "/executions")]);
  const mine = [...own].filter((chunk) => !list.has(chunk));
  expect(mine.length).toBeGreaterThan(0);
  return mine;
};

const documentsOf = (page: Page) => {
  const documents: string[] = [];
  page.on("request", (request) => request.resourceType() === "document" && documents.push(request.url()));
  return documents;
};

test("a page script that fails to load shows the notice, without reloading", async ({ browser, page }) => {
  const mine = await ownChunks(browser);
  await page.route((url) => mine.includes(url.pathname), (route) => route.abort());
  const documents = documentsOf(page);
  await page.goto(agentPath);
  await expect(notice(page)).toBeVisible();
  await expect(notice(page).getByRole("link", { name: "Reload" })).toBeVisible();
  await expect(page.locator("main")).not.toContainText(agent.name);
  expect(documents).toHaveLength(1);
});

test("a failed ?_rsc= request for the page shows the notice", async ({ page }) => {
  await page.route((url) => url.pathname === agentPath && url.search.includes("_rsc="), (route) => route.abort());
  const documents = documentsOf(page);
  await page.goto(agentPath);
  await expect(notice(page)).toBeVisible();
  expect(documents).toHaveLength(1);
});

test("a slow page script is not a failed one", async ({ browser, page }) => {
  const mine = await ownChunks(browser);
  await page.route(
    (url) => mine.includes(url.pathname),
    async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 3_000));
      await route.continue();
    },
  );
  await page.goto(agentPath);
  await expect(page.locator("main")).toContainText(agent.name, { timeout: 60_000 });
  await expect(notice(page)).toBeHidden();
});

test("a failed script that only another page needs doesn't mark a page that loaded", async ({ browser, page }) => {
  // The agents list prefetches the agent page's scripts for its links. One failing must not say this page
  // didn't load (seen by Jayden on 2026-12-26 in 53 of 113 tries).
  // Never block a script that the list needs itself. `/executions` loads one of those only as a prefetch, so
  // it was taken for the agent page's own if that came late (CI, 2026-12-29: the list stayed empty).
  const list = await (await page.request.get("/agents")).text();
  const mine = (await ownChunks(browser)).filter((chunk) => !list.includes(chunk));
  expect(mine.length).toBeGreaterThan(0);
  const blocked: string[] = [];
  await page.route(
    (url) => mine.includes(url.pathname),
    (route) => {
      blocked.push(new URL(route.request().url()).pathname);
      return route.abort();
    },
  );
  await page.goto("/agents");
  await expect(page.locator("main")).toContainText(agent.name, { timeout: 30_000 }); // its data's script can take over 5 s
  await expect.poll(() => blocked.length, { timeout: 30_000 }).toBeGreaterThan(0);
  await page.waitForLoadState("networkidle");
  await expect(notice(page)).toBeHidden();
});
