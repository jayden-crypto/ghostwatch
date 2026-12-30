/**
 * Keeps the share page told about its run (contract §13, Stream, client rules): the stream while it
 * works, `/share/hint` polling while it doesn't, and nothing once the run has ended or the link is gone.
 *
 * - Every `StreamHint`, from a frame or a poll, goes to `onHint`. The page decides what to refetch.
 * - No first frame within CONNECT_MS, or nothing for SILENCE_MS after it (two missed pings), counts as a
 *   broken stream. `hello` comes as soon as the stream opens, so a connect that hangs is given up sooner.
 * - A broken stream is reopened after RECONNECT_MS. After 2 failed reconnects it polls every POLL_MS
 *   and tries the stream again every STREAM_RETRY_MS; the first frame that arrives ends the polling.
 *   It only says `polling` once a poll was answered: with nothing answering it is `offline`, and what the
 *   page shows may be out of date.
 * - `EventSource` cannot see a 401, so a broken stream asks `/share/session`. A 401 there, or on a
 *   poll, means the link was revoked or expired.
 * - `resync()` is for a page that becomes visible again (a phone after a call): it reopens the stream
 *   at once and asks for a hint, whatever state the timers were in.
 * - `connectionLost()` is for a browser that says it lost its network. An open stream can look fine for up to
 *   SILENCE_MS then, so it is dropped and a poll decides at once: a server on this computer still answers.
 */
import { isApiError } from "@/lib/api/errors";
import type { ShareApi, ShareStream } from "@/lib/api/share-client";
import type { StreamHint, StreamMessage } from "@/lib/api/types";

export const SILENCE_MS = 35_000;
export const CONNECT_MS = 15_000;
export const RECONNECT_MS = 3_000;
export const POLL_MS = 3_000;
export const STREAM_RETRY_MS = 30_000;
/** The first attempt and 2 reconnects. */
const FAILURES_BEFORE_POLLING = 3;

export type SyncMode =
  /** Waiting for the stream's first frame. */
  | "connecting"
  | "live"
  /** The stream doesn't work, but polls are answered. */
  | "polling"
  /** Neither the stream nor the newest poll got an answer. It goes on trying. */
  | "offline"
  /** The run is terminal: the stream said `end`, or a poll saw a terminal status. */
  | "ended"
  /** The link was revoked or expired, or the session is gone. */
  | "revoked";

export interface HintSync {
  resync(): void;
  connectionLost(): void;
  stop(): void;
}

export interface HintSyncOptions {
  api: Pick<ShareApi, "openStream" | "hint" | "session">;
  onHint(hint: StreamHint): void;
  onMode(mode: SyncMode): void;
}

const isUnauthorized = (error: unknown) => isApiError(error) && error.code === "unauthorized";

export function startHintSync({ api, onHint, onMode }: HintSyncOptions): HintSync {
  let mode: SyncMode | undefined;
  let finished = false;
  let failures = 0;
  let stream: ShareStream | undefined;
  /** Bumped whenever a stream is opened or dropped, so callbacks of an older one are ignored. */
  let generation = 0;
  let silence: ReturnType<typeof setTimeout> | undefined;
  let reopen: ReturnType<typeof setTimeout> | undefined;
  let poller: ReturnType<typeof setInterval> | undefined;
  /** Polls are numbered: one that hangs until its timeout says nothing once a later one is settled. */
  let polls = 0;
  let settled = 0;

  const setMode = (next: SyncMode) => {
    if (next === mode) return;
    mode = next;
    onMode(next);
  };

  const clearTimers = () => {
    clearTimeout(silence);
    clearTimeout(reopen);
    clearInterval(poller);
    silence = reopen = poller = undefined;
  };

  const dropStream = () => {
    generation += 1;
    stream?.close();
    stream = undefined;
    clearTimeout(silence);
  };

  const finish = (final: SyncMode) => {
    if (finished) return;
    finished = true;
    dropStream();
    clearTimers();
    setMode(final);
  };

  const armSilence = (mine: number, ms: number) => {
    clearTimeout(silence);
    silence = setTimeout(() => {
      if (mine === generation) broke();
    }, ms);
  };

  const onMessage = (mine: number, message: StreamMessage) => {
    if (finished || mine !== generation) return;
    failures = 0;
    clearInterval(poller);
    poller = undefined;
    if (message.event === "revoked") return finish("revoked");
    onHint(message.data);
    if (message.event === "end") return finish("ended");
    setMode("live");
    armSilence(mine, SILENCE_MS);
  };

  const open = () => {
    if (finished) return;
    dropStream();
    const mine = generation;
    stream = api.openStream({
      onMessage: (message) => onMessage(mine, message),
      onError: () => {
        if (mine === generation) broke();
      },
    });
    armSilence(mine, CONNECT_MS);
  };

  const poll = () => {
    const mine = ++polls;
    /** The newest settled poll says whether anything answers, as long as the page depends on polls. */
    const settle = (next: "polling" | "offline") => {
      if (mine < settled) return;
      settled = mine;
      if (!finished && poller !== undefined) setMode(next);
    };
    api.hint().then(
      (hint) => {
        if (finished) return;
        onHint(hint);
        if (hint.execution_status !== "running") finish("ended");
        else settle("polling");
      },
      (error: unknown) => {
        if (isUnauthorized(error)) finish("revoked");
        // Anything else (an outage, a timeout) is tried again on the next tick.
        else settle("offline");
      },
    );
  };

  const startPolling = () => {
    if (poller !== undefined) return;
    poller = setInterval(poll, POLL_MS);
    poll();
  };

  function broke() {
    if (finished) return;
    dropStream();
    failures += 1;
    // Not live any more; polling, if it starts and is answered, says so.
    if (mode === "live") setMode("connecting");
    // EventSource can't tell a revoked link from an outage.
    api.session().catch((error: unknown) => {
      if (isUnauthorized(error)) finish("revoked");
    });
    clearTimeout(reopen);
    if (failures >= FAILURES_BEFORE_POLLING) {
      startPolling();
      reopen = setTimeout(open, STREAM_RETRY_MS);
    } else {
      reopen = setTimeout(open, RECONNECT_MS);
    }
  }

  setMode("connecting");
  open();

  return {
    resync() {
      if (finished) return;
      clearTimeout(reopen);
      reopen = undefined;
      failures = 0;
      poll();
      open();
    },
    connectionLost() {
      failures = FAILURES_BEFORE_POLLING;
      broke();
    },
    stop() {
      finished = true;
      dropStream();
      clearTimers();
    },
  };
}
