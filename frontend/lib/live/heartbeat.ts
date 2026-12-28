/**
 * Tells the gateway that this person is on the run (A9; docs/API.md, `POST /share/heartbeat`): a
 * `POST /share/heartbeat` when the page opens, every HEARTBEAT_MS while it is visible, and at once when it
 * becomes visible again, whether the page streams or polls. The answer says who is here.
 *
 * - The schedule is fixed, not chained to the previous answer: a request may hang up to its 15 s timeout,
 *   and waiting for it would stretch the gap towards the 30 s after which somebody counts as away.
 * - A hidden page sends nothing (timers still fire in a background tab), so a hidden controller tab goes
 *   away as it should.
 * - Only the newest answer counts, by the order the requests were sent, since answers can arrive out of order.
 * - A failed heartbeat clears what was shown, so an old list is never shown as current. A 401 means the
 *   link is gone: it stops.
 */
import { isApiError } from "@/lib/api/errors";
import type { ShareApi } from "@/lib/api/share-client";
import type { Presence } from "@/lib/api/types";

export const HEARTBEAT_MS = 10_000;

export interface HeartbeatAnswer {
  presence: Presence;
  /** `Date.now()` when the answer arrived, for counting down `lease_remaining_ms` (A10). */
  receivedAt: number;
  /** `Date.now()` when its request was sent: the answer knows nothing that happened after. */
  sentAt: number;
}

export interface Heartbeat {
  /** For a page that becomes visible again: send at once and restart the schedule. */
  resync(): void;
  stop(): void;
}

export interface HeartbeatOptions {
  api: Pick<ShareApi, "heartbeat">;
  /** The newest answer, or null once a heartbeat failed. */
  onPresence(answer: HeartbeatAnswer | null): void;
  /** The link was revoked or expired. */
  onUnauthorized(): void;
  /** Defaults to the document's visibility. */
  isVisible?: () => boolean;
}

const documentVisible = () => typeof document === "undefined" || document.visibilityState === "visible";

export function startHeartbeat({ api, onPresence, onUnauthorized, isVisible = documentVisible }: HeartbeatOptions): Heartbeat {
  let stopped = false;
  let sent = 0;
  let newest = 0;
  let timer: ReturnType<typeof setInterval> | undefined;

  const stop = () => {
    stopped = true;
    clearInterval(timer);
    timer = undefined;
  };

  const send = () => {
    if (stopped || !isVisible()) return;
    const order = ++sent;
    const sentAt = Date.now();
    api.heartbeat().then(
      (presence) => {
        if (stopped || order < newest) return;
        newest = order;
        onPresence({ presence, receivedAt: Date.now(), sentAt });
      },
      (error: unknown) => {
        if (stopped || order < newest) return;
        newest = order;
        if (isApiError(error) && error.code === "unauthorized") {
          stop();
          onUnauthorized();
          return;
        }
        onPresence(null);
      },
    );
  };

  const schedule = () => {
    clearInterval(timer);
    send();
    timer = setInterval(send, HEARTBEAT_MS);
  };

  schedule();
  return {
    resync: () => {
      if (!stopped) schedule();
    },
    stop,
  };
}
