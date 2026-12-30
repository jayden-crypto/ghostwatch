/**
 * A share gateway for browser tests with several people: one mock world (lib/api/mock-share.ts), served over HTTP
 * to every browser that joins, each with a cookie of its own. In mock mode every tab has a world to itself, so two
 * people there never meet. The rules are the mock's, not the backend's: this tests the page, not the gateway.
 *
 * It runs inside the test, which can so take it down and bring it back.
 */
import { randomUUID } from "node:crypto";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";

import { ApiError } from "../lib/api/errors";
import { createMockWorld } from "../lib/api/mock";
import type { ShareApi } from "../lib/api/share-client";
import { SHARED_GATEWAY_PORT } from "../playwright.config";

const COOKIE = "gw_participant";

async function bodyOf(request: IncomingMessage) {
  const chunks: Buffer[] = [];
  for await (const chunk of request) chunks.push(chunk as Buffer);
  return chunks.length === 0 ? undefined : JSON.parse(Buffer.concat(chunks).toString());
}

function endpoint(api: ShareApi, method: string, path: string, query: URLSearchParams, token: string, body: never): Promise<unknown> | null {
  const params = Object.fromEntries([...query].map(([name, value]) => [name, Number(value)]));
  switch (`${method} ${path}`) {
    case "POST join":
      return api.join(token, body);
    case "GET session":
      return api.session();
    case "GET trace":
      return api.trace();
    case "GET events":
      return api.events(params);
    case "GET control":
      return api.control();
    case "GET control/changes":
      return api.controlChanges(params);
    case "POST control/request":
      return api.requestControl();
    case "POST control/hand-off":
      return api.handOff((body as { participant_id: string }).participant_id);
    case "POST control/release":
      return api.releaseControl();
    case "GET interventions":
      return api.interventions(params);
    case "POST interventions":
      return api.createIntervention(body);
    case "POST heartbeat":
      return api.heartbeat();
    case "GET hint":
      return api.hint();
    default:
      return null;
  }
}

export async function startGateway() {
  const world = createMockWorld({ latency: () => 5, state: () => null });
  const browsers = new Map<string, ShareApi>();

  async function answer(request: IncomingMessage, response: ServerResponse) {
    const url = new URL(request.url ?? "/", "http://gateway");
    const path = url.pathname.replace("/api/v1/share/", "");
    const cookie = new RegExp(`${COOKIE}=([^;]+)`).exec(request.headers.cookie ?? "")?.[1] ?? randomUUID();
    const api = browsers.get(cookie) ?? world.browser();
    browsers.set(cookie, api);

    if (path === "stream") {
      response.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache, no-transform" });
      const stream = api.openStream({
        onMessage: ({ event, data }) => void response.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
        onError: () => void response.end(),
      });
      response.on("close", () => stream.close());
      return;
    }
    const token = (request.headers.authorization ?? "").replace("Bearer ", "");
    const headers = { "Content-Type": "application/json", "Cache-Control": "no-store" };
    try {
      const result = await endpoint(api, request.method ?? "GET", path, url.searchParams, token, (await bodyOf(request)) as never);
      if (result === null) throw new ApiError("not_found", `No ${request.method} ${path}`, 404);
      const joined = path === "join" ? { "Set-Cookie": `${COOKIE}=${cookie}; HttpOnly; Path=/api/v1/share; SameSite=Strict` } : {};
      response.writeHead(200, { ...headers, ...joined }).end(JSON.stringify(result));
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      const { code, message, details, status } = error;
      response.writeHead(status ?? 500, headers).end(JSON.stringify({ error: { code, message, details } }));
    }
  }

  const server = createServer((request, response) => void answer(request, response));
  const up = () => new Promise<void>((resolve) => server.listen(SHARED_GATEWAY_PORT, "127.0.0.1", resolve));
  /** Stops answering and cuts every open connection, streams included. The world goes on, as an agent would. */
  const down = () =>
    new Promise<void>((resolve) => {
      server.close(() => resolve());
      server.closeAllConnections();
    });
  await up();
  return { dashboard: world.api, up, down };
}
