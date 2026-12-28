import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/errors";
import type { Presence } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

import { HEARTBEAT_MS, startHeartbeat, type HeartbeatAnswer } from "./heartbeat";

const PRESENCE: Presence = fixtures["share.heartbeat"];
const ALONE: Presence = { ...PRESENCE, people: PRESENCE.people.slice(0, 1) };
const unauthorized = () => new ApiError("unauthorized", "Gone.", 401);

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function setup(heartbeat: () => Promise<Presence>, visible = { value: true }) {
  const answers: (HeartbeatAnswer | null)[] = [];
  const onUnauthorized = vi.fn();
  const api = { heartbeat: vi.fn(heartbeat) };
  const beat = startHeartbeat({ api, onPresence: (answer) => answers.push(answer), onUnauthorized, isVisible: () => visible.value });
  return { api, answers, onUnauthorized, beat, visible };
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("startHeartbeat", () => {
  it("sends at once and then every HEARTBEAT_MS, without waiting for a slow answer", async () => {
    const pending = deferred<Presence>();
    const { api, answers, beat } = setup(() => pending.promise);
    expect(api.heartbeat).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(HEARTBEAT_MS * 2);
    expect(api.heartbeat).toHaveBeenCalledTimes(3);
    expect(answers).toEqual([]);
    pending.resolve(PRESENCE);
    await vi.advanceTimersByTimeAsync(0);
    expect(answers.map((answer) => answer?.presence)).toEqual([PRESENCE, PRESENCE, PRESENCE]);
    beat.stop();
  });

  it("sends nothing while the page is hidden, and at once when it is visible again", async () => {
    const { api, beat, visible } = setup(async () => PRESENCE);
    visible.value = false;
    await vi.advanceTimersByTimeAsync(HEARTBEAT_MS * 3);
    expect(api.heartbeat).toHaveBeenCalledTimes(1);
    visible.value = true;
    beat.resync();
    expect(api.heartbeat).toHaveBeenCalledTimes(2);
    // The schedule restarts from the resync.
    await vi.advanceTimersByTimeAsync(HEARTBEAT_MS - 1);
    expect(api.heartbeat).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(api.heartbeat).toHaveBeenCalledTimes(3);
    beat.stop();
  });

  it("keeps the newest answer by send order, when an older one arrives later", async () => {
    const first = deferred<Presence>();
    const second = deferred<Presence>();
    const calls = [first, second];
    const { answers, beat } = setup(() => calls.shift()!.promise);
    await vi.advanceTimersByTimeAsync(HEARTBEAT_MS);
    second.resolve(ALONE);
    await vi.advanceTimersByTimeAsync(0);
    first.resolve(PRESENCE);
    await vi.advanceTimersByTimeAsync(0);
    expect(answers.map((answer) => answer?.presence)).toEqual([ALONE]);
    beat.stop();
  });

  it("reports a failed heartbeat as null, then the next answer again", async () => {
    let fail = true;
    const { answers, beat } = setup(async () => {
      if (fail) throw new ApiError("network_error", "Offline.");
      return PRESENCE;
    });
    await vi.advanceTimersByTimeAsync(0);
    fail = false;
    await vi.advanceTimersByTimeAsync(HEARTBEAT_MS);
    expect(answers.map((answer) => answer?.presence ?? null)).toEqual([null, PRESENCE]);
    beat.stop();
  });

  it("stops on a 401", async () => {
    const { api, answers, onUnauthorized } = setup(() => Promise.reject(unauthorized()));
    await vi.advanceTimersByTimeAsync(HEARTBEAT_MS * 2);
    expect(api.heartbeat).toHaveBeenCalledTimes(1);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect(answers).toEqual([]);
  });

  it("reports nothing after stop", async () => {
    const pending = deferred<Presence>();
    const { api, answers, beat } = setup(() => pending.promise);
    beat.stop();
    beat.resync();
    pending.resolve(PRESENCE);
    await vi.advanceTimersByTimeAsync(HEARTBEAT_MS * 2);
    expect(api.heartbeat).toHaveBeenCalledTimes(1);
    expect(answers).toEqual([]);
  });
});
