"use client";

/**
 * The control tab of a controllable run: every pause, resume and instruction, who sent it and when,
 * linked to the raw event that confirmed it (contract §14), and who got control or gave it up (A10).
 * Shown only when the run is controllable.
 */
import { AuditTimeline } from "@/components/control/audit-timeline";
import { ErrorState, Panel } from "@/components/data/states";
import { Skeleton } from "@/components/ui/skeleton";
import { useControlChanges, useInterventions } from "@/lib/api/hooks";
import type { ID } from "@/lib/api/types";

/** The contract's maximum page size. */
const PAGE_SIZE = 200;

export function ControlTab({ executionId, running }: { executionId: ID; running: boolean }) {
  const { data, error, refetch } = useInterventions(executionId, { limit: PAGE_SIZE }, { enabled: true, running });
  const changes = useControlChanges(executionId, { enabled: true, running });
  return (
    <Panel title="Who did what">
      {data ? (
        <AuditTimeline
          rows={data.items}
          total={data.total}
          changes={changes.data?.items}
          changesError={changes.data ? null : changes.error}
          ended={!running}
          eventHref={(seq) => `/executions/${executionId}?tab=events&seq=${seq}`}
        />
      ) : error ? (
        <ErrorState compact error={error} onRetry={() => void refetch()} title="The history could not be loaded" />
      ) : (
        <div role="group" aria-busy="true" aria-label="Loading the history" className="flex flex-col gap-2">
          <Skeleton className="h-4 w-72" />
          <Skeleton className="h-4 w-56" />
        </div>
      )}
    </Panel>
  );
}
