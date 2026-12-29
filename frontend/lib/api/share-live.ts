/**
 * The live share adapter: `fetch` and `EventSource` against `/api/v1/share` on the page's own origin,
 * where the forwarder passes them on to the share gateway (contract §13).
 *
 * The participant cookie is HttpOnly and scoped to `/api/v1/share`, so the browser sends it and this
 * code never sees it. Every request gives up after REQUEST_TIMEOUT_MS: on a phone that has lost its
 * connection a fetch can otherwise hang for minutes.
 */
import type { ShareApi } from "./share-client";
import { ApiError, parseErrorEnvelope } from "./errors";
import { toQuery } from "./live";
import { STREAM_EVENT_NAMES, type StreamMessage } from "./types";

export const SHARE_API_BASE = "/api/v1/share";
export const REQUEST_TIMEOUT_MS = 15_000;
/** Statuses a proxy (the forwarder, the tunnel) gives when nothing is answering behind it. */
const GATEWAY_DOWN = new Set([502, 503, 504]);

export function createLiveShareApi(
  baseUrl: string = SHARE_API_BASE,
  fetcher: typeof fetch = (...args) => fetch(...args),
  openEventSource: (url: string) => EventSource = (url) => new EventSource(url),
): ShareApi {
  async function request<T>(method: "GET" | "POST", path: string, body?: unknown, token?: string): Promise<T> {
    const headers: Record<string, string> = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (token !== undefined) headers.Authorization = `Bearer ${token}`;
    const unreachable = (error: unknown) => {
      const timedOut = error instanceof DOMException && error.name === "TimeoutError";
      return new ApiError(
        "network_error",
        timedOut
          ? `The share server did not answer within ${REQUEST_TIMEOUT_MS / 1000} s. Check your connection.`
          : "Could not reach the share server. Check your connection.",
      );
    };
    let response: Response;
    try {
      response = await fetcher(`${baseUrl}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        cache: "no-store",
        credentials: "same-origin",
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        // The browser finishes a POST even if the tab is closed right after the click. Otherwise a pause could get lost.
        keepalive: method === "POST",
      });
    } catch (error) {
      throw unreachable(error);
    }

    // The forwarder answers 502 when the gateway behind it is down: that is an outage, not a bad answer.
    if (GATEWAY_DOWN.has(response.status) && !(response.headers.get("content-type") ?? "").includes("json")) {
      throw new ApiError("network_error", "The share server is not reachable right now. Try again in a moment.", response.status);
    }
    let payload: unknown;
    try {
      payload = await response.json();
    } catch (error) {
      // The timeout also covers the body: a connection lost halfway is not a malformed answer.
      if (error instanceof DOMException) throw unreachable(error);
      throw new ApiError("invalid_response", `${method} ${path} answered HTTP ${response.status} without a JSON body.`, response.status);
    }
    if (response.ok) return payload as T;
    const envelope = parseErrorEnvelope(payload);
    if (!envelope) {
      throw new ApiError(
        "invalid_response",
        `${method} ${path} answered HTTP ${response.status} without the contract's error envelope.`,
        response.status,
      );
    }
    throw new ApiError(envelope.code, envelope.message, response.status, envelope.details);
  }

  return {
    join: (token, body) => request("POST", "/join", body, token),
    session: () => request("GET", "/session"),
    trace: () => request("GET", "/trace"),
    events: (params) => request("GET", `/events${toQuery(params)}`),
    control: () => request("GET", "/control"),
    interventions: (params) => request("GET", `/interventions${toQuery(params)}`),
    createIntervention: (body) => request("POST", "/interventions", body),
    controlChanges: (params) => request("GET", `/control/changes${toQuery(params)}`),
    requestControl: () => request("POST", "/control/request"),
    handOff: (participantId) => request("POST", "/control/hand-off", { participant_id: participantId }),
    releaseControl: () => request("POST", "/control/release"),
    heartbeat: () => request("POST", "/heartbeat"),
    hint: () => request("GET", "/hint"),
    openStream({ onMessage, onError }) {
      const source = openEventSource(`${baseUrl}/stream`);
      // EventSource retries by itself after an error; close it instead, so the page alone decides when to reconnect.
      let closed = false;
      const close = () => {
        closed = true;
        source.close();
      };
      const broke = () => {
        if (closed) return;
        close();
        onError?.();
      };
      for (const event of STREAM_EVENT_NAMES) {
        source.addEventListener(event, (message) => {
          let data: unknown;
          try {
            data = JSON.parse((message as MessageEvent<string>).data);
          } catch {
            broke();
            return;
          }
          onMessage({ event, data } as StreamMessage);
        });
      }
      source.onerror = broke;
      return { close };
    },
  };
}

export const liveShareApi = createLiveShareApi();
