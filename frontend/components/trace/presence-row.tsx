"use client";

/**
 * Who is on a running run that was shared (plan A9), asked every 10 s. The dashboard says nothing about
 * itself being there. No row when nobody is, when the run has ended, when the last answer failed, or when
 * the last answer is older than two polls (a tab that was hidden): an older list is never shown as current.
 */
import { useEffect, useState } from "react";

import { PeopleHere } from "@/components/control/people-here";
import { isPresenceFresh, PRESENCE_POLL_MS, usePresence } from "@/lib/api/hooks";
import type { ID, RunControl } from "@/lib/api/types";

export function PresenceRow({ executionId, running, control }: { executionId: ID; running: boolean; control: RunControl | undefined }) {
  const presence = usePresence(executionId, running);
  const { refetch } = presence;
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return;
    const tick = () => setNow(Date.now());
    const timer = setInterval(tick, PRESENCE_POLL_MS / 2);
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      tick();
      void refetch();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [running, refetch]);

  if (!running || !presence.data || presence.isError || !isPresenceFresh(presence.dataUpdatedAt, now)) return null;
  // The API keeps the last controller after the run ends, so it is only said while the run is running.
  return (
    <div className="shrink-0 px-6 pb-3">
      <PeopleHere people={presence.data.people} controllerId={control?.controller?.id ?? null} youId={null} />
    </div>
  );
}
