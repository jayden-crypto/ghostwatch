/**
 * The share-only server (plan §2, contract §13): the same build as the dashboard, started with
 * `npm run start:share`, in front of a fake gateway (e2e/fake-share-gateway.mjs). These are HTTP checks
 * against the real server process, because buffering and compression only show up there.
 */
import { readdirSync } from "node:fs";
import { join, relative, sep } from "node:path";

import { expect, test } from "@playwright/test";

import { DASHBOARD_PORT, FAKE_GATEWAY_PORT, SHARE_ONLY_PORT } from "../playwright.config";

const SHARE = `http://127.0.0.1:${SHARE_ONLY_PORT}`;
const DASHBOARD = `http://127.0.0.1:${DASHBOARD_PORT}`;
const GATEWAY = `http://127.0.0.1:${FAKE_GATEWAY_PORT}`;

/** Every page in app/, as a URL: generated, so a page added later is covered without editing this. */
function appPages(): string[] {
  const root = join(__dirname, "..", "app");
  const pages: string[] = [];
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) walk(path);
      else if (entry.name === "page.tsx") {
        const segments = relative(root, dir)
          .split(sep)
          .filter((segment) => segment && !/^\(.*\)$/.test(segment)) // route groups add nothing to the URL
          .map((segment) => (segment.startsWith("[") ? "exe_00000000000000000000000000000000" : segment));
        pages.push(`/${segments.join("/")}`);
      }
    }
  };
  walk(root);
  return pages;
}

test.describe("share-only mode", () => {
  test("answers 404 for every dashboard page and API path, prefetches included", async ({ request }) => {
    const pages = appPages().filter((page) => page !== "/live");
    expect(pages.length).toBeGreaterThan(10);
    const others = [
      "/api/v1/executions",
      "/api/v1/health",
      "/_next/image?url=%2Ffavicon.ico&w=64&q=75",
      "/_next/data/x/executions.json",
      "/live/x",
      "/nope",
      // Encoded slashes through an allowed prefix (raw dot segments are unit-tested in lib/share-paths.test.ts:
      // this client resolves them before sending).
      "/_next/static/..%2F..%2Fexecutions",
      "/api/v1/share/..%2Fexecutions",
      "/%6Cive",
    ];
    for (const path of [...pages, ...others]) {
      const response = await request.get(`${SHARE}${path}`, { maxRedirects: 0 });
      expect(response.status(), path).toBe(404);
      expect(await response.text(), path).toBe("Not found");
      // React Server Component requests for the same paths, as a client-side navigation would send.
      const rsc = await request.get(`${SHARE}${path}`, { headers: { RSC: "1", "Next-Router-Prefetch": "1" }, maxRedirects: 0 });
      expect(rsc.status(), `${path} (RSC)`).toBe(404);
    }
  });

  test("serves the build's static assets, and leaves the dashboard alone", async ({ request }) => {
    const home = await request.get(`${DASHBOARD}/`);
    expect(home.status()).toBe(200);
    const asset = (await home.text()).match(/\/_next\/static\/[^"']+\.js/)?.[0];
    expect(asset).toBeTruthy();
    expect((await request.get(`${SHARE}${asset}`)).status()).toBe(200);
    // The dashboard has the forwarder route too, but only the share-only server forwards, whatever the
    // environment says (the dashboard server here is started with SHARE_ONLY=1 to show it).
    expect((await request.get(`${DASHBOARD}/api/v1/share/session`)).status()).toBe(404);
    expect((await request.get(`${SHARE}/live`)).status()).not.toBe(500);
  });

  test("cannot be framed, and may load and call only itself", async ({ request, page }) => {
    const { "content-security-policy": policy, ...headers } = (await request.get(`${SHARE}/live`)).headers();
    expect(policy).toContain("frame-ancestors 'none'");
    expect(policy).toContain("default-src 'self'");
    expect(headers).toMatchObject({ "x-frame-options": "DENY", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer" });
    expect((await request.get(`${DASHBOARD}/`)).headers()["x-frame-options"]).toBe("DENY");

    const refused: string[] = [];
    page.on("console", (message) => {
      if (/Content Security Policy/i.test(message.text())) refused.push(message.text());
    });
    await page.goto(`${SHARE}/live`);
    await expect(page.getByRole("heading").first()).toBeVisible();
    expect(refused).toEqual([]);
  });

  test("forwards §13 requests with only what the gateway needs, and its own X-Forwarded-Proto", async ({ request }) => {
    const response = await request.post(`${SHARE}/api/v1/share/join`, {
      headers: {
        Authorization: "Bearer gws_test",
        "Content-Type": "application/json",
        "X-Forwarded-Proto": "http",
        "X-Forwarded-For": "203.0.113.9",
        "X-Forwarded-Host": "evil.example",
      },
      data: { display_name: "Dana" },
    });
    expect(response.status()).toBe(200);
    const cookie = response.headersArray().find((header) => header.name.toLowerCase() === "set-cookie")?.value;
    expect(cookie).toBe("gw_participant=fake; HttpOnly; Path=/api/v1/share; SameSite=Strict; Secure; Max-Age=600");

    const { echoed } = (await response.json()) as { echoed: { method: string; path: string; headers: Record<string, string>; body: string } };
    expect(echoed).toMatchObject({ method: "POST", path: "/api/v1/share/join", body: '{"display_name":"Dana"}' });
    expect(echoed.headers["x-forwarded-proto"]).toBe("https"); // from SHARE_PUBLIC_ORIGIN, not the request
    expect(echoed.headers.authorization).toBe("Bearer gws_test");
    expect(echoed.headers["x-forwarded-for"]).toBeUndefined();
    expect(echoed.headers["x-forwarded-host"]).toBeUndefined();
    expect(echoed.headers.host).toBe(`127.0.0.1:${FAKE_GATEWAY_PORT}`);

    // Paths that are not §13 endpoints never reach the gateway.
    expect((await request.get(`${SHARE}/api/v1/share/agents`)).status()).toBe(404);
    expect((await request.get(`${SHARE}/api/v1/share/join`)).status()).toBe(405);
  });

  test("streams frames as they come, uncompressed, and closes the gateway's stream when the reader leaves", async () => {
    const reader = new AbortController();
    const response = await fetch(`${SHARE}/api/v1/share/stream`, { headers: { "Accept-Encoding": "gzip, br" }, signal: reader.signal });
    expect(response.headers.get("content-type")).toContain("text/event-stream");
    expect(response.headers.get("content-encoding")).toBeNull();
    expect(response.headers.get("cache-control")).toBe("no-cache, no-transform");

    // The fake gateway sends a ping every 200 ms. Buffered on the way, they would arrive in one lump.
    const arrivals: number[] = [];
    const decoder = new TextDecoder();
    const body = response.body!.getReader();
    let text = "";
    while (arrivals.length < 5) {
      const { value, done } = await body.read();
      if (done) break;
      text += decoder.decode(value, { stream: true });
      const frames = text.split("\n\n");
      text = frames.pop() ?? "";
      for (const frame of frames) if (frame.startsWith("event: ping")) arrivals.push(Date.now());
    }
    expect(arrivals).toHaveLength(5);
    expect(arrivals[4] - arrivals[0]).toBeGreaterThan(500);

    const open = async () => ((await (await fetch(`${GATEWAY}/__state`)).json()) as { openStreams: number }).openStreams;
    expect(await open()).toBeGreaterThanOrEqual(1);
    reader.abort();
    await expect.poll(open, { timeout: 5_000 }).toBe(0);
  });
});
