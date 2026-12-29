"use client";

/**
 * Limits that would have stopped a call of this run and none of the agent's earlier good runs, each with what it would
 * have done to all of the agent's stored runs (GET /executions/{id}/limit-suggestions).
 *
 * A suggestion is no finding: a number that goes up all the time looks the same as a mistake. The text says so.
 */
import { ErrorState } from "@/components/data/states";
import { CopyButton } from "@/components/data/values";
import { Skeleton } from "@/components/ui/skeleton";
import { useLimitSuggestions } from "@/lib/api/hooks";
import type { BacktestGroup, ID, LimitSuggestions } from "@/lib/api/types";
import { formatCount } from "@/lib/format";

const WHY_NONE: Record<NonNullable<LimitSuggestions["reason"]>, string> = {
  no_numbers: "No tool of this run got a number as an argument, so there is nothing to limit.",
  too_few_good_runs: "There is too little to compare with: at least 5 earlier good runs need a number in the same argument.",
  nothing_unusual: "No number was higher than in the agent's earlier good runs, so no limit would have told this run from them.",
};

const stopped = ({ runs, runs_blocked }: BacktestGroup) => `${formatCount(runs_blocked)} of ${formatCount(runs)}`;

export function SuggestedLimit({ executionId, onOpenStep }: { executionId: ID; onOpenStep: (stepId: ID) => void }) {
  const { data, error, refetch } = useLimitSuggestions(executionId);
  return (
    <section aria-labelledby="suggested-limit" className="mt-8 border-t border-line pt-5">
      <h2 id="suggested-limit" className="text-sm font-medium">
        Suggested limit
      </h2>
      {error ? (
        <ErrorState error={error} onRetry={() => void refetch()} title="The suggestions could not be loaded" />
      ) : data === undefined ? (
        <Skeleton className="mt-3 h-16 w-full rounded-lg" />
      ) : data.suggestions.length === 0 ? (
        <p className="mt-1 text-fg-muted">{data.reason && WHY_NONE[data.reason]}</p>
      ) : (
        <>
          <p className="mt-1 max-w-3xl text-fg-muted">
            A tool of this run got a higher number than in all of the agent&apos;s earlier good runs. That doesn&apos;t mean that anything is
            wrong: an invoice number that goes up all the time looks the same.
          </p>
          <ul className="mt-3 flex flex-col gap-3">
            {data.suggestions.map(({ step_id, observed, code, backtest }) => (
              <li key={code + backtest.tool_name} className="rounded-lg border border-line p-4">
                <p className="break-words">
                  <button type="button" onClick={() => onOpenStep(step_id)} className="font-mono text-xs underline underline-offset-2 hover:text-fg">
                    {backtest.tool_name}
                  </button>{" "}
                  got <span className="font-mono text-xs">{backtest.field}</span> = {observed === null ? "a number too large to show" : String(observed)}.
                  The highest in an earlier good run was {String(backtest.max_value)}.
                </p>
                <div className="relative mt-3">
                  <pre className="overflow-x-auto rounded-md border border-line-subtle bg-raised/50 p-3 pr-10 font-mono text-xs">
                    @gw.tool(limits=[{code}])
                  </pre>
                  <CopyButton value={`@gw.tool(limits=[${code}])`} label="the limit" className="absolute right-2 top-2" />
                </div>
                <p className="mt-3 text-xs text-fg-muted">
                  On all stored runs that called this tool, it would have stopped a call in {stopped(backtest.good)} good runs and{" "}
                  {stopped(backtest.other)} others. A run counts as good if it completed without a serious anomaly, and so may this one. Like
                  this, the limit only reports. <span className="font-mono">mode=&quot;enforce&quot;</span> makes it stop the call.
                </p>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
