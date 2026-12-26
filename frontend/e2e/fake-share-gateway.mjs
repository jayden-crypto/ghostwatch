/**
 * A stand-in for the share gateway, for e2e/share-only.spec.ts: just enough of §13's paths to check what
 * the forwarder passes on. It is not the gateway's logic, and nothing here is contract data.
 *
 *     node e2e/fake-share-gateway.mjs 3299
 *
 * GET /__state (never reachable through the forwarder) says how many streams are open and what the
 * last request looked like.
 */
import { createServer } from "node:http";

const port = Number(process.argv[2] ?? 3299);
let openStreams = 0;
let lastRequest = null;

const server = createServer((request, response) => {
  const url = new URL(request.url ?? "/", "http://gateway");
  if (url.pathname === "/__state") {
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ openStreams, lastRequest }));
    return;
  }
  const chunks = [];
  request.on("data", (chunk) => chunks.push(chunk));
  request.on("end", () => {
    lastRequest = { method: request.method, path: url.pathname, search: url.search, headers: request.headers, body: Buffer.concat(chunks).toString() };

    if (url.pathname === "/api/v1/share/stream") {
      openStreams += 1;
      response.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no" });
      response.write("retry: 3000\n\n");
      let n = 0;
      const timer = setInterval(() => {
        n += 1;
        response.write(`event: ping\ndata: {"n":${n},"sent_at":${Date.now()}}\n\n`);
      }, 200);
      // The response's close, not the request's: a request closes as soon as its body has been read.
      response.on("close", () => {
        clearInterval(timer);
        openStreams -= 1;
      });
      return;
    }
    if (url.pathname === "/api/v1/share/join") {
      response.writeHead(200, {
        "Content-Type": "application/json",
        "Set-Cookie": "gw_participant=fake; HttpOnly; Path=/api/v1/share; SameSite=Strict; Secure; Max-Age=600",
      });
      response.end(JSON.stringify({ echoed: lastRequest }));
      return;
    }
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ echoed: lastRequest }));
  });
});

server.listen(port, "127.0.0.1", () => console.log(`fake share gateway on http://127.0.0.1:${port}`));
