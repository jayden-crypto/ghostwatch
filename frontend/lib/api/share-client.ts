/**
 * The share page's door to data: the gateway's `/share/*` endpoints (contract §13), for one participant.
 *
 * Kept apart from `api` so the share-only build never loads dashboard code. Like `api`, it picks an
 * adapter from NEXT_PUBLIC_API_MODE on first use: live talks to `/api/v1/share` on the page's own
 * origin (the forwarder), mock to the in-memory world in ./mock.
 *
 * Debug override in mock mode: `?__gateway` talks to `/api/v1/share` too, so that several browsers can
 * share one world (e2e/two-people.spec.ts).
 */
import { API_MODE } from "./config";
import type {
  ControlChange,
  ID,
  Intervention,
  InterventionCreateBody,
  Page,
  Presence,
  PageParams,
  RunControl,
  ShareEventListParams,
  ShareJoinBody,
  ShareSession,
  StoredEvent,
  StreamHint,
  StreamMessage,
  Trace,
} from "./types";

export interface ShareStreamHandlers {
  /** Every frame, `revoked` included. The stream does not close itself: call `close()` on `end` and `revoked`. */
  onMessage(message: StreamMessage): void;
  /**
   * The stream could not open or broke. Called at most once, and the stream is closed by then: both
   * adapters leave reconnecting to the page. `EventSource` cannot tell a 401 from an outage: ask `session()`.
   */
  onError?(): void;
}

export interface ShareStream {
  close(): void;
}

/** One method per §13 endpoint. Both adapters implement exactly this. */
export interface ShareApi {
  /** POST /share/join with the link's token. Sets the participant cookie; a browser that has one rejoins. */
  join(token: string, body: ShareJoinBody): Promise<ShareSession>;
  /** GET /share/session */
  session(): Promise<ShareSession>;
  /** GET /share/trace */
  trace(): Promise<Trace>;
  /** GET /share/events */
  events(params?: ShareEventListParams): Promise<Page<StoredEvent>>;
  /** GET /share/control */
  control(): Promise<RunControl>;
  /** GET /share/interventions */
  interventions(params?: PageParams): Promise<Page<Intervention>>;
  /** POST /share/interventions. Controller only. */
  createIntervention(body: InterventionCreateBody): Promise<Intervention>;
  /** GET /share/control/changes: everybody who got control or gave it up, oldest first. */
  controlChanges(params?: PageParams): Promise<Page<ControlChange>>;
  /** POST /share/control/request: takes control if it is free or the controller is away, else asks for it. */
  requestControl(): Promise<RunControl>;
  /** POST /share/control/hand-off. Controller only. */
  handOff(participantId: ID): Promise<RunControl>;
  /** POST /share/control/release: gives control up without naming anybody. Controller only. */
  releaseControl(): Promise<RunControl>;
  /** POST /share/heartbeat: this person is here. Answers who else is. */
  heartbeat(): Promise<Presence>;
  /** GET /share/hint, the polling fallback. */
  hint(): Promise<StreamHint>;
  /** GET /share/stream as server-sent events. */
  openStream(handlers: ShareStreamHandlers): ShareStream;
}

const gatewayAsked = () => typeof window !== "undefined" && new URLSearchParams(window.location.search).has("__gateway");

let adapter: Promise<ShareApi> | undefined;

function loadAdapter(): Promise<ShareApi> {
  adapter ??= (
    API_MODE === "live" || gatewayAsked()
      ? import("./share-live").then((module) => module.liveShareApi)
      : import("./mock").then((module) => module.mockShareApi)
  ).catch((error: unknown) => {
    adapter = undefined; // a chunk that failed to load is tried again next time
    throw error;
  });
  return adapter;
}

/** Loads the adapter on first use, then calls it. */
const call =
  <A extends unknown[], R>(pick: (api: ShareApi) => (...args: A) => Promise<R>) =>
  async (...args: A): Promise<R> =>
    pick(await loadAdapter())(...args);

export const shareApi: ShareApi = {
  join: call((a) => a.join),
  session: call((a) => a.session),
  trace: call((a) => a.trace),
  events: call((a) => a.events),
  control: call((a) => a.control),
  interventions: call((a) => a.interventions),
  createIntervention: call((a) => a.createIntervention),
  controlChanges: call((a) => a.controlChanges),
  requestControl: call((a) => a.requestControl),
  handOff: call((a) => a.handOff),
  releaseControl: call((a) => a.releaseControl),
  heartbeat: call((a) => a.heartbeat),
  hint: call((a) => a.hint),
  // The handle is returned at once, before the adapter has loaded; closing it early means it never opens.
  openStream(handlers) {
    let stream: ShareStream | undefined;
    let closed = false;
    loadAdapter().then(
      (loaded) => {
        if (!closed) stream = loaded.openStream(handlers);
      },
      () => {
        if (!closed) handlers.onError?.();
      },
    );
    return {
      close() {
        closed = true;
        stream?.close();
      },
    };
  },
};
