/**
 * Who paused, resumed or instructed a shared run, when, and which event in its log confirmed it
 * (contract §14). Presentational, with no data hooks, so /live and the dashboard both use it.
 *
 * A row without a confirming event says so and why; it is never shown as confirmed (`lib/control/audit.ts`).
 */
import Link from "next/link";

import { PersonName } from "@/components/control/person-name";
import { Timestamp } from "@/components/data/values";
import type { Intervention } from "@/lib/api/types";
import { auditOf } from "@/lib/control/audit";
import { CONTROL_STATE, INTERVENTION_ACTION } from "@/lib/enums";
import { cn } from "@/lib/utils";

function EventRef({ seq, href }: { seq: number; href: ((seq: number) => string) | undefined }) {
  const label = `event ${seq}`;
  return href ? (
    <Link href={href(seq)} className="num font-mono text-fg underline-offset-2 hover:underline">
      {label}
    </Link>
  ) : (
    <span className="num font-mono text-fg">{label}</span>
  );
}

export function AuditTimeline({
  rows,
  total,
  ended,
  eventHref,
}: {
  rows: Intervention[];
  /** How many rows the run has: more than `rows` when only a page is shown. */
  total: number;
  ended: boolean;
  /** Where the raw event with this seq is shown; without it the seq is plain text. */
  eventHref?: (seq: number) => string;
}) {
  if (rows.length === 0) {
    return <p className="text-sm text-fg-muted">Nobody has paused, resumed or instructed this run.</p>;
  }
  return (
    <div className="flex flex-col gap-2">
      <ol className="flex flex-col">
        {rows.map((row) => {
          const { outcome, read } = auditOf(row, ended);
          const Icon = INTERVENTION_ACTION[row.action].icon;
          return (
            <li key={row.id} data-testid="audit-row" data-confirmed={outcome.kind === "confirmed" || undefined} className="flex gap-3 border-b border-line-subtle py-2.5 last:border-0">
              <Icon className="mt-0.5 size-4 shrink-0 text-fg-muted" aria-hidden="true" />
              <div className="flex min-w-0 flex-col gap-1 text-sm">
                <p>
                  <span className="font-medium">{INTERVENTION_ACTION[row.action].label}</span>
                  <span className="text-fg-muted">
                    {" "}
                    from <PersonName person={row.actor} />, <Timestamp value={row.created_at} />
                  </span>
                </p>
                {row.text !== null && <p className="break-words text-fg-muted">“{row.text}”</p>}
                <p className="text-xs text-fg-subtle" title="The run's control state when this was sent, and the state it asked for">
                  {CONTROL_STATE[row.control_state_before].label} → {CONTROL_STATE[row.control_state_after].label.toLowerCase()}
                </p>
                <p className={cn("text-xs", outcome.kind === "confirmed" ? "text-fg-muted" : "text-timed-out")}>
                  {outcome.kind === "confirmed" ? (
                    <>
                      Confirmed by <EventRef seq={outcome.seq} href={eventHref} />: {outcome.what.toLowerCase()}
                      {outcome.at && (
                        <>
                          , <Timestamp value={outcome.at} />
                        </>
                      )}
                      .
                    </>
                  ) : (
                    outcome.why
                  )}
                </p>
                {read && (
                  <p className={cn("text-xs", read.kind === "read" ? "text-fg-muted" : "text-fg-subtle")}>
                    {read.kind === "read" ? (
                      <>
                        Read, by <EventRef seq={read.seq} href={eventHref} />
                        {read.at && (
                          <>
                            , <Timestamp value={read.at} />
                          </>
                        )}
                        .
                      </>
                    ) : (
                      read.why
                    )}
                  </p>
                )}
              </div>
            </li>
          );
        })}
      </ol>
      {total > rows.length && (
        <p className="text-xs text-fg-subtle">
          Showing the first {rows.length} of {total}.
        </p>
      )}
    </div>
  );
}
