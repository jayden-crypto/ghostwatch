/**
 * One shared run from start to end, with nothing faked: the real agent, API, share gateway and pages, and three
 * browsers that join by link, watch, pause, instruct, hand control over and resume. The e2e tests use sample data or
 * a small stand-in for the gateway, so only this shows that the parts fit together. Takes about two minutes.
 *
 *     cd backend && uv run python -m scripts.share_stack     # in another terminal; builds the pages
 *     cd frontend && node scripts/real-story.mjs             # PW_CHANNEL=chrome to use the installed Chrome
 *
 * Not part of CI: it needs a database, four servers and the demo's real timing.
 */
import { spawn } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { chromium, devices, expect as baseExpect } from "@playwright/test";

const DASHBOARD = "http://localhost:3000";
const API = "http://127.0.0.1:8001/api/v1";
const DEMO = join(dirname(fileURLToPath(import.meta.url)), "../../demo");
const INSTRUCTION = "Stop all refunds. Finance is checking them first.";
const expect = baseExpect.configure({ timeout: 25_000 });

const startedAt = Date.now();
const say = (text) => console.log(`${((Date.now() - startedAt) / 1000).toFixed(1).padStart(6)} s  ${text}`);

const agent = spawn("uv", ["run", "python", "-u", "share_demo.py"], { cwd: DEMO });
let printed = "";
for (const stream of [agent.stdout, agent.stderr]) stream.on("data", (data) => (printed += data));
const agentEnded = new Promise((resolve) => agent.on("exit", resolve));

async function linkFor(role) {
  for (let tries = 0; tries < 300; tries++) {
    const link = printed.match(new RegExp(`${role}\\s*: (\\S+)`))?.[1];
    if (link) return link;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`The agent gave no ${role} link. It said:\n${printed}`);
}

const browser = await chromium.launch({ channel: process.env.PW_CHANNEL });
/** Errors on any page, and answers that refuse something. None are expected. */
const problems = new Set();

async function open(who, options) {
  const page = await (await browser.newContext(options)).newPage();
  page.on("pageerror", (error) => problems.add(`${who}: ${error.message}`));
  page.on("console", (message) => {
    // Refused answers are looked at below, and being offline for a moment is part of the story.
    if (message.type() === "error" && !/^Failed to load resource/.test(message.text())) problems.add(`${who}: ${message.text()}`);
  });
  page.on("response", (response) => {
    const path = new URL(response.url()).pathname;
    // Somebody new isn't signed in yet: the page asks, and then shows the form.
    const isNew = response.status() === 401 && path === "/api/v1/share/session" && response.request().method() === "GET";
    if (response.status() >= 400 && !isNew) problems.add(`${who}: HTTP ${response.status()} for ${path}`);
  });
  return page;
}

async function joinRun(who, link, options) {
  const page = await open(who, options);
  await page.goto(link);
  await page.getByLabel("Your name").fill(who);
  await page.getByRole("button", { name: "Join" }).click();
  await expect(page.getByTestId("sync-badge")).toHaveAttribute("data-mode", "live");
  return page;
}

const control = (page) => page.getByRole("region", { name: "Run control" });

try {
  const [controllerLink, viewerLink] = [await linkFor("controller"), await linkFor("viewer")];
  const remote = await joinRun("Remote", controllerLink);
  const host = await joinRun("Host", controllerLink);
  const guest = await joinRun("Guest", viewerLink, devices["Pixel 7"]);
  const everybody = [remote, host, guest];
  await expect(control(remote)).toContainText("You have control.");
  await expect(control(host)).toContainText("Remote (name not verified) has control");
  await expect(guest.getByText(/watching with a viewer link/)).toBeVisible();
  say("three people joined");

  agent.stdin.write("\n");
  await expect(host.getByText("Paid $42.00")).toBeVisible();
  say("the agent paid the first refund");

  await control(remote).getByRole("button", { name: "Pause" }).click();
  for (const page of everybody) await expect(page.getByTestId("control-note")).toContainText(/^Paused right before/);
  say("paused, and everybody sees it");

  await control(remote).getByLabel("Instruction for the agent").fill(INSTRUCTION);
  await control(remote).getByRole("button", { name: "Send instruction" }).click();
  await expect(control(guest).getByTestId("instruction").first()).toContainText("From Remote");

  await guest.context().setOffline(true);
  await expect(guest.getByTestId("sync-badge")).not.toHaveAttribute("data-mode", "live");
  await guest.context().setOffline(false);
  await expect(guest.getByTestId("sync-badge")).toHaveAttribute("data-mode", "live");
  say("the guest was offline and is back");

  await control(host).getByRole("button", { name: "Ask for control" }).click();
  await control(remote).getByRole("button", { name: "Hand off to Host" }).click();
  await expect(control(host)).toContainText("You have control.");
  const room = await open("Control room", undefined);
  await room.goto(`${DASHBOARD}/control-room`);
  await expect(room.getByText("Waiting for somebody to resume it")).toBeVisible();
  say("control changed hands, and the control room shows the pause");

  await control(host).getByRole("button", { name: "Resume" }).click();
  await expect(host.getByTestId("control-note")).toHaveCount(0);
  await expect(host.getByText("Left for a person: an instruction was sent").first()).toBeVisible({ timeout: 60_000 });
  say("resumed, and the agent holds the refunds back");

  for (const page of everybody) await expect(page.getByText(/The run has ended/).first()).toBeVisible({ timeout: 150_000 });
  if ((await agentEnded) !== 0) throw new Error("The agent failed.");
  const [run] = (await (await fetch(`${API}/executions?limit=1`)).json()).items;
  baseExpect(run.status).toBe("completed");

  await room.goto(`${DASHBOARD}/executions/${run.id}?tab=control`);
  await expect(room.getByText("Who did what")).toBeVisible();
  await expect(room.getByText(INSTRUCTION).first()).toBeVisible();
  say("the run is over, and its page says who did what");
  if (problems.size > 0) throw new Error(`Problems on the pages:\n- ${[...problems].join("\n- ")}`);
  say("everything worked");
} catch (error) {
  console.error(`${error.message}\n\nThe agent said:\n${printed.replace(/https?:\S+/g, "<link>")}`);
  process.exitCode = 1;
} finally {
  agent.kill("SIGINT");
  await browser.close();
}
