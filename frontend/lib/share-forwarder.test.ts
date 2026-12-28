// @vitest-environment node
import { describe, expect, it, vi } from "vitest";

import { forwardShareRequest, MAX_BODY_BYTES } from "./share-forwarder";

const GATEWAY = "http://127.0.0.1:8002";

function recorder(answer: () => Response = () => Response.json({ ok: true })) {
  const calls: { url: string; init: RequestInit }[] = [];
  const fetcher = vi.fn(async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init: init ?? {} });
    return answer();
  }) as unknown as typeof fetch;
  return { calls, fetcher };
}

const forward = (request: Request, path: string[], fetcher: typeof fetch, proto: "https" | "http" = "https") =>
  forwardShareRequest(request, path, { gateway: GATEWAY, proto, fetcher });

describe("the share forwarder", () => {
  it("passes on only the §13 endpoints with their methods", async () => {
    const { calls, fetcher } = recorder();
    const unknown = [["executions"], ["share"], ["trace", "x"], [], ["__proto__"], ["constructor"], ["control", "x"], ["control", "request", "x"], ["control/request"], ["control", ""]];
    for (const path of unknown) {
      const response = await forward(new Request(`http://localhost:3001/api/v1/share/${path.join("/")}`), path, fetcher);
      expect(response.status).toBe(404);
    }
    const wrongMethod = await forward(new Request("http://localhost:3001/api/v1/share/join"), ["join"], fetcher);
    expect(wrongMethod.status).toBe(405);
    expect(wrongMethod.headers.get("Allow")).toBe("POST");
    const handOffByGet = await forward(new Request("http://localhost:3001/api/v1/share/control/hand-off"), ["control", "hand-off"], fetcher);
    expect(handOffByGet.status).toBe(405);
    expect(calls).toHaveLength(0);

    await forward(new Request("http://localhost:3001/api/v1/share/events?after_seq=4&limit=50"), ["events"], fetcher);
    await forward(new Request("http://localhost:3001/api/v1/share/control/changes?limit=10"), ["control", "changes"], fetcher);
    const post = (path: string[]) => new Request(`http://localhost:3001/api/v1/share/${path.join("/")}`, { method: "POST" });
    for (const path of [["control", "request"], ["control", "hand-off"], ["control", "release"], ["heartbeat"]]) await forward(post(path), path, fetcher);
    expect(calls.map((call) => call.url)).toEqual([
      `${GATEWAY}/api/v1/share/events?after_seq=4&limit=50`,
      `${GATEWAY}/api/v1/share/control/changes?limit=10`,
      `${GATEWAY}/api/v1/share/control/request`,
      `${GATEWAY}/api/v1/share/control/hand-off`,
      `${GATEWAY}/api/v1/share/control/release`,
      `${GATEWAY}/api/v1/share/heartbeat`,
    ]);
  });

  it("sends only the headers the gateway reads, and sets X-Forwarded-Proto itself", async () => {
    const { calls, fetcher } = recorder();
    const request = new Request("http://localhost:3001/api/v1/share/join", {
      method: "POST",
      headers: {
        Authorization: "Bearer tok",
        Cookie: "gw_participant=abc",
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-Forwarded-Proto": "http",
        "X-Forwarded-For": "203.0.113.9",
        "X-Forwarded-Host": "evil.example",
        Origin: "https://evil.example",
      },
      body: JSON.stringify({ display_name: "Dana" }),
    });
    await forward(request, ["join"], fetcher, "https");

    const headers = new Headers(calls[0].init.headers);
    expect([...headers.keys()].sort()).toEqual(["accept", "accept-encoding", "authorization", "content-type", "cookie", "x-forwarded-proto"]);
    expect(headers.get("x-forwarded-proto")).toBe("https");
    expect(headers.get("accept-encoding")).toBe("identity");
    expect(calls[0].init.redirect).toBe("manual");
    expect(new TextDecoder().decode(calls[0].init.body as Uint8Array)).toBe('{"display_name":"Dana"}');
  });

  it("says http when there is no https public origin, whatever the request claims", async () => {
    const { calls, fetcher } = recorder();
    await forward(new Request("http://localhost:3001/api/v1/share/session", { headers: { "X-Forwarded-Proto": "https" } }), ["session"], fetcher, "http");
    expect(new Headers(calls[0].init.headers).get("x-forwarded-proto")).toBe("http");
  });

  it("passes every Set-Cookie back with its attributes, and nothing else of the gateway's", async () => {
    const cookie = "gw_participant=s3cret; HttpOnly; Path=/api/v1/share; SameSite=Strict; Secure; Max-Age=3600";
    const { fetcher } = recorder(() => {
      const headers = new Headers({ "Content-Type": "application/json", Server: "uvicorn", "Content-Encoding": "gzip", "Content-Length": "9" });
      headers.append("Set-Cookie", cookie);
      headers.append("Set-Cookie", "other=1; Path=/api/v1/share");
      return new Response('{"a":1}', { status: 200, headers });
    });
    const response = await forward(new Request("http://localhost:3001/api/v1/share/session"), ["session"], fetcher);
    expect(response.headers.getSetCookie()).toEqual([cookie, "other=1; Path=/api/v1/share"]);
    expect(response.headers.get("content-type")).toBe("application/json");
    for (const name of ["server", "content-encoding", "content-length"]) expect(response.headers.get(name)).toBeNull();
    expect(await response.json()).toEqual({ a: 1 });
  });

  it("passes the gateway's errors on as they are", async () => {
    const envelope = { error: { code: "unauthorized", message: "No valid participant cookie.", details: null } };
    const { fetcher } = recorder(() => Response.json(envelope, { status: 401 }));
    const response = await forward(new Request("http://localhost:3001/api/v1/share/trace"), ["trace"], fetcher);
    expect(response.status).toBe(401);
    expect(await response.json()).toEqual(envelope);
  });

  it("answers 502 when the gateway is not there", async () => {
    const fetcher = vi.fn(async () => {
      throw new TypeError("fetch failed");
    }) as unknown as typeof fetch;
    const response = await forward(new Request("http://localhost:3001/api/v1/share/hint"), ["hint"], fetcher);
    expect(response.status).toBe(502);
  });

  it("refuses a body over 64 KB without reading it all or calling the gateway", async () => {
    const { calls, fetcher } = recorder();
    const big = new Request("http://localhost:3001/api/v1/share/interventions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "x".repeat(MAX_BODY_BYTES + 1),
    });
    const response = await forward(big, ["interventions"], fetcher);
    expect(response.status).toBe(400);
    expect(await response.json()).toMatchObject({ error: { code: "bad_request" } });

    const chunks = new ReadableStream<Uint8Array>({
      pull(controller) {
        controller.enqueue(new Uint8Array(16 * 1024)); // never ends: only the limit can stop it
      },
    });
    const unbounded = new Request("http://localhost:3001/api/v1/share/interventions", {
      method: "POST",
      body: chunks,
      duplex: "half",
    } as RequestInit);
    expect((await forward(unbounded, ["interventions"], fetcher)).status).toBe(400);
    expect(calls).toHaveLength(0);
  });

  it("keeps a stream uncompressed and closes the gateway request when the browser leaves", async () => {
    let upstreamSignal: AbortSignal | undefined;
    let cancelled = false;
    const fetcher = vi.fn(async (_url: string | URL | Request, init?: RequestInit) => {
      upstreamSignal = init?.signal ?? undefined;
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(new TextEncoder().encode("retry: 3000\n\n"));
        },
        cancel() {
          cancelled = true;
        },
      });
      return new Response(body, { headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" } });
    }) as unknown as typeof fetch;

    const response = await forward(new Request("http://localhost:3001/api/v1/share/stream"), ["stream"], fetcher);
    expect(response.headers.get("cache-control")).toBe("no-cache, no-transform");
    expect(response.headers.get("x-accel-buffering")).toBe("no");
    const reader = response.body!.getReader();
    expect(new TextDecoder().decode((await reader.read()).value)).toBe("retry: 3000\n\n");

    await reader.cancel();
    expect(upstreamSignal?.aborted).toBe(true);
    expect(cancelled).toBe(true);
  });

  it("closes the gateway request when the request itself is aborted", async () => {
    let upstreamSignal: AbortSignal | undefined;
    const fetcher = vi.fn(async (_url: string | URL | Request, init?: RequestInit) => {
      upstreamSignal = init?.signal ?? undefined;
      return new Response(new ReadableStream(), { headers: { "Content-Type": "text/event-stream" } });
    }) as unknown as typeof fetch;
    const browser = new AbortController();
    await forward(new Request("http://localhost:3001/api/v1/share/stream", { signal: browser.signal }), ["stream"], fetcher);
    expect(upstreamSignal?.aborted).toBe(false);
    browser.abort();
    expect(upstreamSignal?.aborted).toBe(true);
  });
});
