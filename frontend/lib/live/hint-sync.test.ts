import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/errors";
import type { ShareStreamHandlers } from "@/lib/api/share-client";
import type { ShareSession, StreamHint } from "@/lib/api/types";

import { CONNECT_MS, POLL_MS, RECONNECT_MS, SILENCE_MS, STREAM_RETRY_MS, startHintSync, type SyncMode } from "./hint-sync";

const hint = (overrides: Partial<StreamHint> = {}): StreamHint => ({
  execution_id: "exe_1",
  execution_status: "running",
  last_seq: 1,
  last_intervention_ordinal: 0,
  control_revision: 0,
  control_state: "running",
  ...overrides,
});

const unauthorized = () => new ApiError("unauthorized", "gone", 401);

function fakeApi() {
  const streams: { handlers: ShareStreamHandlers; closed: boolean }[] = [];
  const api = {
    openStream: vi.fn((handlers: ShareStreamHandlers) => {
      const entry = { handlers, closed: false };
      streams.push(entry);
      return { close: () => (entry.closed = true) };
    }),
    hint: vi.fn(async () => hint()),
    session: vi.fn(async () => ({}) as ShareSession),
  };
  const latest = () => streams[streams.length - 1];
  return { api, streams, latest };
}

function setup() {
  const fake = fakeApi();
  const hints: StreamHint[] = [];
  const modes: SyncMode[] = [];
  const sync = startHintSync({ api: fake.api, onHint: (h) => hints.push(h), onMode: (m) => modes.push(m) });
  return { ...fake, hints, modes, sync };
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("startHintSync", () => {
  it("passes every hint on and is live after the first frame", () => {
    const { latest, hints, modes } = setup();
    expect(modes).toEqual(["connecting"]);
    latest().handlers.onMessage({ event: "hello", data: hint() });
    latest().handlers.onMessage({ event: "changed", data: hint({ last_seq: 2 }) });
    latest().handlers.onMessage({ event: "ping", data: hint({ last_seq: 2 }) });
    expect(hints.map((h) => h.last_seq)).toEqual([1, 2, 2]);
    expect(modes).toEqual(["connecting", "live"]);
  });

  it("stops saying live as soon as the stream breaks", () => {
    const { latest, modes } = setup();
    latest().handlers.onMessage({ event: "hello", data: hint() });
    latest().handlers.onError?.();
    expect(modes).toEqual(["connecting", "live", "connecting"]);
    vi.advanceTimersByTime(RECONNECT_MS);
    latest().handlers.onMessage({ event: "hello", data: hint() });
    expect(modes.at(-1)).toBe("live");
  });

  it("closes on end and on revoked, and opens nothing more", () => {
    const ended = setup();
    ended.latest().handlers.onMessage({ event: "end", data: hint({ execution_status: "completed" }) });
    expect(ended.latest().closed).toBe(true);
    expect(ended.modes.at(-1)).toBe("ended");
    expect(ended.hints).toHaveLength(1);

    const revoked = setup();
    revoked.latest().handlers.onMessage({ event: "revoked", data: {} });
    expect(revoked.modes.at(-1)).toBe("revoked");
    expect(revoked.hints).toHaveLength(0);

    vi.advanceTimersByTime(STREAM_RETRY_MS * 2);
    expect(ended.api.openStream).toHaveBeenCalledTimes(1);
    expect(revoked.api.openStream).toHaveBeenCalledTimes(1);
  });

  it("reconnects after SILENCE_MS without a frame", () => {
    const { api, latest } = setup();
    latest().handlers.onMessage({ event: "hello", data: hint() });
    vi.advanceTimersByTime(SILENCE_MS - 1);
    latest().handlers.onMessage({ event: "ping", data: hint() });
    vi.advanceTimersByTime(SILENCE_MS - 1);
    expect(api.openStream).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(1);
    expect(latest().closed).toBe(true);
    vi.advanceTimersByTime(RECONNECT_MS);
    expect(api.openStream).toHaveBeenCalledTimes(2);
  });

  it("gives up on a connect that never sends a first frame after CONNECT_MS, and polls after 3 of them", async () => {
    const { api, latest, modes } = setup();
    for (let i = 0; i < 3; i++) {
      vi.advanceTimersByTime(CONNECT_MS - 1);
      expect(latest().closed).toBe(false);
      vi.advanceTimersByTime(1);
      expect(latest().closed).toBe(true);
      if (i < 2) vi.advanceTimersByTime(RECONNECT_MS);
    }
    expect(modes).toEqual(["connecting"]); // no poll was answered yet
    await vi.advanceTimersByTimeAsync(0);
    expect(modes.at(-1)).toBe("polling");
    expect(api.openStream).toHaveBeenCalledTimes(3);
  });

  it("polls after 2 failed reconnects, retries the stream every 30 s, and stops polling on a frame", async () => {
    const { api, latest, modes } = setup();
    latest().handlers.onError?.();
    vi.advanceTimersByTime(RECONNECT_MS);
    latest().handlers.onError?.();
    vi.advanceTimersByTime(RECONNECT_MS);
    expect(api.openStream).toHaveBeenCalledTimes(3);
    expect(api.hint).not.toHaveBeenCalled();
    latest().handlers.onError?.();
    expect(api.hint).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(0);
    expect(modes.at(-1)).toBe("polling");

    await vi.advanceTimersByTimeAsync(POLL_MS * 2);
    expect(api.hint).toHaveBeenCalledTimes(3);
    expect(api.openStream).toHaveBeenCalledTimes(3);
    await vi.advanceTimersByTimeAsync(STREAM_RETRY_MS - POLL_MS * 2);
    expect(api.openStream).toHaveBeenCalledTimes(4);

    latest().handlers.onMessage({ event: "hello", data: hint() });
    expect(modes.at(-1)).toBe("live");
    const polls = api.hint.mock.calls.length;
    await vi.advanceTimersByTimeAsync(POLL_MS * 3);
    expect(api.hint).toHaveBeenCalledTimes(polls);
  });

  it("ends when a poll sees a terminal run", async () => {
    const { api, latest, modes, hints } = setup();
    api.hint.mockResolvedValue(hint({ execution_status: "failed", last_seq: 9 }));
    for (let i = 0; i < 3; i++) {
      latest().handlers.onError?.();
      vi.advanceTimersByTime(RECONNECT_MS);
    }
    await vi.advanceTimersByTimeAsync(0);
    expect(hints.at(-1)?.last_seq).toBe(9);
    expect(modes.at(-1)).toBe("ended");
    const polls = api.hint.mock.calls.length;
    const opened = api.openStream.mock.calls.length;
    await vi.advanceTimersByTimeAsync(STREAM_RETRY_MS * 2);
    expect(api.hint).toHaveBeenCalledTimes(polls);
    expect(api.openStream).toHaveBeenCalledTimes(opened);
  });

  it("asks /share/session when the stream breaks, and a 401 means the link is gone", async () => {
    const { api, latest, modes } = setup();
    api.session.mockRejectedValue(unauthorized());
    latest().handlers.onError?.();
    expect(api.session).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(0);
    expect(modes.at(-1)).toBe("revoked");
    await vi.advanceTimersByTimeAsync(STREAM_RETRY_MS);
    expect(api.openStream).toHaveBeenCalledTimes(1);
  });

  it("a 401 on a poll means the link is gone; other poll errors are retried", async () => {
    const { api, latest, modes } = setup();
    api.hint.mockRejectedValueOnce(new Error("offline"));
    for (let i = 0; i < 3; i++) {
      latest().handlers.onError?.();
      vi.advanceTimersByTime(RECONNECT_MS);
    }
    await vi.advanceTimersByTimeAsync(0);
    expect(modes.at(-1)).toBe("polling");
    api.hint.mockRejectedValueOnce(unauthorized());
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(modes.at(-1)).toBe("revoked");
  });

  it("says offline, not polling, while polls get no answer, and polling once one does", async () => {
    const { api, latest, modes } = setup();
    latest().handlers.onMessage({ event: "hello", data: hint() });
    api.hint.mockRejectedValue(new Error("offline"));
    for (let i = 0; i < 3; i++) {
      latest().handlers.onError?.();
      await vi.advanceTimersByTimeAsync(RECONNECT_MS);
    }
    expect(modes).toEqual(["connecting", "live", "connecting", "offline"]);
    api.hint.mockResolvedValue(hint());
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(modes.at(-1)).toBe("polling");
    latest().handlers.onError?.();
    await vi.advanceTimersByTimeAsync(STREAM_RETRY_MS);
    latest().handlers.onMessage({ event: "hello", data: hint() });
    expect(modes.at(-1)).toBe("live");
  });

  it("a lost network drops the stream and lets a poll decide at once", async () => {
    const { api, latest, modes, sync } = setup();
    api.hint.mockRejectedValue(new Error("offline"));
    latest().handlers.onMessage({ event: "hello", data: hint() });
    sync.connectionLost();
    await vi.advanceTimersByTimeAsync(0);
    expect(modes).toEqual(["connecting", "live", "connecting", "offline"]);
    // A server on this computer answers without a network.
    api.hint.mockResolvedValue(hint());
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(modes.at(-1)).toBe("polling");
    sync.resync();
    latest().handlers.onMessage({ event: "hello", data: hint() });
    expect(modes.at(-1)).toBe("live");
  });

  it("a poll that hung doesn't undo what a later one said, nor what the stream says", async () => {
    const { api, latest, modes } = setup();
    let failFirst!: (error: Error) => void;
    let failLast!: (error: Error) => void;
    const hanging = (keep: (reject: (error: Error) => void) => void) =>
      new Promise<StreamHint>((_, reject) => keep(reject));
    api.hint.mockImplementationOnce(() => hanging((reject) => (failFirst = reject)));
    for (let i = 0; i < 3; i++) {
      latest().handlers.onError?.();
      if (i < 2) vi.advanceTimersByTime(RECONNECT_MS);
    }
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(modes.at(-1)).toBe("polling");
    failFirst(new Error("timeout"));
    await vi.advanceTimersByTimeAsync(0);
    expect(modes.at(-1)).toBe("polling");

    // The stream is back while the newest poll still hangs.
    await vi.advanceTimersByTimeAsync(STREAM_RETRY_MS - POLL_MS);
    api.hint.mockImplementationOnce(() => hanging((reject) => (failLast = reject)));
    await vi.advanceTimersByTimeAsync(POLL_MS);
    latest().handlers.onMessage({ event: "hello", data: hint() });
    failLast(new Error("timeout"));
    await vi.advanceTimersByTimeAsync(0);
    expect(modes.at(-1)).toBe("live");
  });

  it("resync reopens the stream at once and asks for a hint, even while waiting to reconnect", async () => {
    const { api, latest, hints, sync } = setup();
    for (let i = 0; i < 3; i++) {
      latest().handlers.onError?.();
      vi.advanceTimersByTime(RECONNECT_MS);
    }
    await vi.advanceTimersByTimeAsync(0);
    const opened = api.openStream.mock.calls.length;
    const polled = api.hint.mock.calls.length;
    const seen = hints.length;
    // Hidden for a while (a phone call): the 30 s retry is still pending.
    sync.resync();
    expect(api.openStream).toHaveBeenCalledTimes(opened + 1);
    expect(api.hint).toHaveBeenCalledTimes(polled + 1);
    await vi.advanceTimersByTimeAsync(0);
    expect(hints.length).toBe(seen + 1);
  });

  it("ignores frames from a stream it has already dropped, and stop() ends everything", () => {
    const { api, streams, latest, hints, sync } = setup();
    latest().handlers.onError?.();
    vi.advanceTimersByTime(RECONNECT_MS);
    streams[0].handlers.onMessage({ event: "hello", data: hint({ last_seq: 5 }) });
    expect(hints).toHaveLength(0);
    sync.stop();
    expect(latest().closed).toBe(true);
    vi.advanceTimersByTime(STREAM_RETRY_MS * 2);
    expect(api.openStream).toHaveBeenCalledTimes(2);
  });
});
