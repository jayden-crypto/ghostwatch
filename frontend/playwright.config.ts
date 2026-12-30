import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end smoke tests (F13). They drive a production build of the dashboard in mock mode, so
 * they need no backend: every response comes from mocks/sample-data through lib/api/mock.ts.
 *
 * The same build is also started in share-only mode (`npm run start:share`), in front of a fake share
 * gateway, for e2e/share-only.spec.ts. Playwright starts the servers in this order and waits for each,
 * so the build has finished before the second server starts.
 *
 * Browser: Microsoft Edge on Windows (it ships with the OS, so nothing has to be downloaded),
 * Playwright's own Chromium elsewhere (`npx playwright install chromium`). PW_CHANNEL overrides.
 */
export const DASHBOARD_PORT = 3100;
export const SHARE_ONLY_PORT = 3101;
export const FAKE_GATEWAY_PORT = 3299;
/** A second share-only server, in front of the gateway that e2e/two-people.spec.ts starts itself. */
export const TWO_PEOPLE_PORT = 3102;
export const SHARED_GATEWAY_PORT = 3298;
const channel = process.env.PW_CHANNEL ?? (process.platform === "win32" ? "msedge" : undefined);

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://localhost:${DASHBOARD_PORT}`,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 }, channel } }],
  webServer: [
    {
      command: `node e2e/fake-share-gateway.mjs ${FAKE_GATEWAY_PORT}`,
      url: `http://127.0.0.1:${FAKE_GATEWAY_PORT}/__state`,
      reuseExistingServer: false,
    },
    {
      command: `npm run build && npm run start -- -p ${DASHBOARD_PORT}`,
      url: `http://localhost:${DASHBOARD_PORT}`,
      // Mock mode whatever a local .env.local says: process env wins over env files.
      // SHARE_ONLY=1 must not turn the forwarder on: only start:share can (e2e/share-only.spec.ts).
      env: { NEXT_PUBLIC_API_MODE: "mock", SHARE_ONLY: "1" },
      reuseExistingServer: false,
      timeout: 240_000,
    },
    {
      command: `npm run start:share -- -p ${SHARE_ONLY_PORT}`,
      // Any answer means it is up; in share-only mode a 404 is the right one for most paths.
      url: `http://127.0.0.1:${SHARE_ONLY_PORT}/favicon.ico`,
      env: {
        NEXT_PUBLIC_API_MODE: "mock",
        SHARE_GATEWAY_URL: `http://127.0.0.1:${FAKE_GATEWAY_PORT}`,
        SHARE_PUBLIC_ORIGIN: "https://share.example",
      },
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: `npm run start:share -- -p ${TWO_PEOPLE_PORT}`,
      url: `http://127.0.0.1:${TWO_PEOPLE_PORT}/favicon.ico`,
      env: { NEXT_PUBLIC_API_MODE: "mock", SHARE_GATEWAY_URL: `http://127.0.0.1:${SHARED_GATEWAY_PORT}`, SHARE_PUBLIC_ORIGIN: "" },
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
