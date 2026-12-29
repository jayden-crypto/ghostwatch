import { describe, expect, it, vi } from "vitest";

import { ApiError } from "./errors";
import { REQUEST_TIMEOUT_MS, createLiveShareApi } from "./share-live";
import type { StreamMessage } from "./types";

const BASE = "/api/v1/share";

const json = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const failure = async (promise: Promise<unknown>): Promise<ApiError> => {
  try {
    await promise;
  } catch (error) {
    if (error instanceof ApiError) return error;
    throw error;
  }
  throw new Error("expected the request to fail");
};

/** Enough of an EventSource to deliver named events and errors. */
class FakeEventSource {
  listeners = new Map<string, (message: MessageEvent<string>) => void>();
  onerror: (() => void) | null = null;
  closed = false;
  constructor(readonly url: string) {}
  addEventListener(name: string, listener: (message: MessageEvent<string>) => void) {
    this.listeners.set(name, listener);
  }
  close() {
    this.closed = true;
  }
  emit(name: string, data: string) {
    this.listeners.get(name)?.({ data } as MessageEvent<string>);
  }
}

describe("live share adapter", () => {
  it("calls the §13 paths on its own origin, sending the cookie and a timeout", async () => {
    const fetcher = vi.fn<typeof fetch>(async () => json(200, {}));
    const api = createLiveShareApi(BASE, fetcher);
    await api.session();
    await api.events({ after_seq: 4, limit: 100 });
    await api.interventions({ limit: 20 });
    await api.createIntervention({ action: "pause", client_request_id: "req-1" });
    await api.hint();
    await api.heartbeat();
    expect(fetcher.mock.calls.map(([url, init]) => [init?.method, url, init?.body])).toEqual([
      ["GET", `${BASE}/session`, undefined],
      ["GET", `${BASE}/events?after_seq=4&limit=100`, undefined],
      ["GET", `${BASE}/interventions?limit=20`, undefined],
      ["POST", `${BASE}/interventions`, '{"action":"pause","client_request_id":"req-1"}'],
      ["GET", `${BASE}/hint`, undefined],
      ["POST", `${BASE}/heartbeat`, undefined],
    ]);
    // A POST without a body says nothing about its content type.
    expect(new Headers(fetcher.mock.calls.at(-1)![1]?.headers).has("Content-Type")).toBe(false);
    for (const [, init] of fetcher.mock.calls) {
      expect(init?.credentials).toBe("same-origin");
      expect(init?.signal).toBeInstanceOf(AbortSignal);
    }
  });

  it("lets what a person did arrive even if they close the tab at once", async () => {
    const fetcher = vi.fn<typeof fetch>(async () => json(200, {}));
    const api = createLiveShareApi(BASE, fetcher);
    await api.createIntervention({ action: "pause", client_request_id: "req-1" });
    await api.handOff("prt_2");
    await api.releaseControl();
    await api.control();
    expect(fetcher.mock.calls.map(([, init]) => init?.keepalive)).toEqual([true, true, true, false]);
  });

  it("joins with the link's token as a bearer token, and sends it nowhere else", async () => {
    const fetcher = vi.fn<typeof fetch>(async () => json(200, {}));
    const api = createLiveShareApi(BASE, fetcher);
    await api.join("gws_token", { display_name: "Sam" });
    await api.control();
    const [join, control] = fetcher.mock.calls.map(([, init]) => init?.headers as Record<string, string>);
    expect(join.Authorization).toBe("Bearer gws_token");
    expect(control.Authorization).toBeUndefined();
  });

  it("says so when the server does not answer in time", async () => {
    const api = createLiveShareApi(BASE, async () => {
      throw new DOMException("The operation timed out.", "TimeoutError");
    });
    const error = await failure(api.hint());
    expect(error.code).toBe("network_error");
    expect(error.message).toContain(`${REQUEST_TIMEOUT_MS / 1000} s`);
    const offline = createLiveShareApi(BASE, async () => {
      throw new TypeError("Failed to fetch");
    });
    expect((await failure(offline.hint())).message).toBe("Could not reach the share server. Check your connection.");
  });

  it("turns the error envelope into an ApiError", async () => {
    const envelope = { error: { code: "not_in_control", message: "Somebody else has.", details: { controller: null } } };
    const error = await failure(createLiveShareApi(BASE, async () => json(409, envelope)).releaseControl());
    expect(error).toMatchObject({ code: "not_in_control", message: "Somebody else has.", status: 409, details: { controller: null } });
    const html = await failure(createLiveShareApi(BASE, async () => new Response("<html>", { status: 500 })).session());
    expect(html).toMatchObject({ code: "invalid_response", status: 500 });
  });

  it("reads a proxy's 502 with no JSON as the gateway being down, not as a bad answer", async () => {
    for (const status of [502, 503, 504]) {
      const down = await failure(createLiveShareApi(BASE, async () => new Response("The share gateway did not answer.", { status })).hint());
      expect(down).toMatchObject({ code: "network_error", status });
    }
    // A 503 with the contract's envelope is the gateway's own answer, and is passed on as it is.
    const envelope = { error: { code: "internal_error", message: "Database down.", details: null } };
    const own = await failure(createLiveShareApi(BASE, async () => json(503, envelope)).hint());
    expect(own).toMatchObject({ code: "internal_error", status: 503 });
  });

  it("passes the stream's named events on, reports errors and closes", () => {
    let source: FakeEventSource | undefined;
    const api = createLiveShareApi(BASE, fetch, (url) => {
      source = new FakeEventSource(url);
      return source as unknown as EventSource;
    });
    const messages: StreamMessage[] = [];
    const onError = vi.fn();
    const stream = api.openStream({ onMessage: (m) => messages.push(m), onError });
    expect(source!.url).toBe(`${BASE}/stream`);
    source!.emit("hello", '{"last_seq":4}');
    source!.emit("revoked", "{}");
    expect(messages).toEqual([
      { event: "hello", data: { last_seq: 4 } },
      { event: "revoked", data: {} },
    ]);
    stream.close();
    expect(source!.closed).toBe(true);
  });

  it("closes itself on the first error, so EventSource does not retry behind the page", () => {
    const sources: FakeEventSource[] = [];
    const api = createLiveShareApi(BASE, fetch, (url) => {
      sources.push(new FakeEventSource(url));
      return sources.at(-1) as unknown as EventSource;
    });
    const onError = vi.fn();
    api.openStream({ onMessage: () => {}, onError });
    sources[0].onerror?.();
    sources[0].onerror?.();
    expect(sources[0].closed).toBe(true);
    expect(onError).toHaveBeenCalledTimes(1);

    api.openStream({ onMessage: () => {}, onError });
    sources[1].emit("changed", "not json");
    expect(sources[1].closed).toBe(true);
    expect(onError).toHaveBeenCalledTimes(2);
  });

  it("treats a timeout while reading the answer as a lost connection", async () => {
    const api = createLiveShareApi(BASE, async () => {
      const response = json(200, {});
      response.json = () => Promise.reject(new DOMException("The operation timed out.", "TimeoutError"));
      return response;
    });
    expect((await failure(api.hint())).code).toBe("network_error");
  });
});
