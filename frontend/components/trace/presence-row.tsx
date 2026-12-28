"use client";

/**
 * Who is on a running run that was shared (plan A9), asked every 10 s. The dashboard says nothing about
 * itself being there. No row when nobody is, when the run has ended, or when the last answer failed: an
 * older list is never shown as current.
 */
import { PeopleHere } from "@/components/control/people-here";
import { usePresence } from "@/lib/api/hooks";
import type { ID, RunControl } from "@/lib/api/types";

export function PresenceRow({ executionId, running, control }: { executionId: ID; running: boolean; control: RunControl | undefined }) {
  const presence = usePresence(executionId, running);
  if (!running || !presence.data || presence.isError) return null;
  // The API keeps the last controller after the run ends, so it is only said while the run is running.
  return <PeopleHere people={presence.data.people} controllerId={control?.controller?.id ?? null} youId={null} />;
}
