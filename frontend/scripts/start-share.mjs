/**
 * `npm run start:share`: the dashboard's production build started a second time, as the share-only
 * server a tunnel reaches (plan §2). It answers only for the share page, its assets and the
 * /api/v1/share forwarder; every other path gets a plain 404 before Next sees the request.
 *
 * The check is here, in front of Next, and not in a proxy.ts in the build: a proxy changes how the
 * dashboard's own pages stream (e2e/no-frames.spec.ts fails with one), and the dashboard must not change.
 *
 *     npm run start:share                 # 127.0.0.1:3001
 *     npm run start:share -- -p 3101 -H 0.0.0.0
 *
 * Reads SHARE_GATEWAY_URL and SHARE_PUBLIC_ORIGIN (see .env.example, FRONTEND section). Run
 * `npm run build` first.
 */
import { createServer } from "node:http";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import next from "next";

import { isServedWhenShareOnly, SHARE_ONLY_MARKER } from "../lib/share-paths.ts";

function option(args, names, fallback) {
  const at = args.findIndex((arg) => names.includes(arg));
  return at >= 0 && args[at + 1] ? args[at + 1] : fallback;
}

const args = process.argv.slice(2);
const port = Number(option(args, ["-p", "--port"], process.env.PORT ?? "3001"));
const hostname = option(args, ["-H", "--hostname"], "127.0.0.1");

// The page may load and call only this server, and no other site may frame it. Next puts inline scripts and styles
// into its pages, so those have to stay allowed. X-Frame-Options comes from next.config.ts.
const HEADERS = {
  "Content-Security-Policy": [
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; "),
  "Referrer-Policy": "no-referrer",
};

process.env.NODE_ENV = "production";
globalThis[SHARE_ONLY_MARKER] = true; // read by the forwarder's route handler, in this same process

const app = next({ dev: false, dir: join(dirname(fileURLToPath(import.meta.url)), ".."), hostname, port });
const handle = app.getRequestHandler();
await app.prepare();

const server = createServer((request, response) => {
  if (!isServedWhenShareOnly(request.url ?? "/")) {
    response.writeHead(404, { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" });
    response.end("Not found");
    return;
  }
  for (const [name, value] of Object.entries(HEADERS)) response.setHeader(name, value);
  handle(request, response);
});
server.listen(port, hostname, () => console.log(`share-only server on http://${hostname}:${port}`));

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => {
    server.close();
    process.exit(0);
  });
}
