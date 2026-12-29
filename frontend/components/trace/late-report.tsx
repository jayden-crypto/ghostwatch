/**
 * Above the steps of a run that Ghostwatch timed out: what the agent sent afterwards, and what that does not
 * change. When the log could not be read it says that this isn't known, so no step passes for being on time.
 * Nothing is shown for a run that ended in any other way.
 */
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import type { EventType } from "@/lib/api/types";
import { pluralize } from "@/lib/format";
import type { LateEvents } from "@/lib/trace/late";

const END: Partial<Record<EventType, string>> = {
  "execution.completed": "completed",
  "execution.failed": "failed",
  "execution.timed_out": "timed out",
};

export function LateReport({
  late,
  error,
  onRetry,
  watching,
  loading,
}: {
  /** Undefined while the event log has not been read; null when Ghostwatch didn't time this run out. */
  late: LateEvents | null | undefined;
  error: unknown;
  onRetry: () => void;
  /** Whether the page still looks for more. */
  watching: boolean;
  /** Whether the event log of a timed-out run is being read. */
  loading: boolean;
}) {
  if (late === null) return null;
  if (late === undefined) {
    if (loading) return <p className="mx-6 mb-4 text-xs text-fg-muted">Checking whether anything arrived after the timeout…</p>;
    if (!error) return null;
    return (
      <div role="alert" className="mx-6 mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-timed-out">
        <span>Not known whether any of these steps arrived after a timeout: {errorMessage(error)}</span>
        <Button variant="outline" size="xs" onClick={onRetry}>
          Retry
        </Button>
      </div>
    );
  }
  const more = watching ? "This page looks for more every 5 seconds." : "This page has stopped looking for more. Reload it to look again.";
  return (
    <section aria-label="After the timeout" data-testid="late-report" className="mx-6 mb-4 shrink-0 rounded-md border border-l-2 border-line-subtle border-l-timed-out bg-surface px-3 py-2">
      {late.count === 0 ? (
        <p className="text-fg-muted">Ghostwatch timed this run out. Nothing from the agent has arrived since. {more}</p>
      ) : (
        <>
          <p>
            Ghostwatch timed this run out, then received {pluralize(late.count, "more event")} from the agent.{" "}
            {late.agentEnd ? `The agent reported the run as ${END[late.agentEnd]}.` : `The agent has not reported an end. ${more}`}
          </p>
          <p className="mt-1 text-xs text-fg-muted">
            {late.steps.size > 0 && "Steps marked “late” started or ended in those events. "}
            The run stays as it ended: status, duration, tokens and cost are those at the timeout, without what came later. Only the step count includes
            late steps.
            {late.agentEnd && " When the agent reported its end, the run was investigated once more, so Investigations can list it twice."}
          </p>
        </>
      )}
    </section>
  );
}
