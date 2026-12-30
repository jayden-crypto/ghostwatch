/**
 * Who paused, resumed or instructed a shared run, when, and which event in its log confirmed it
 * (contract §14). Presentational, with no data hooks, so /live and the dashboard both use it.
 *
 * A row without a confirming event says so and why; it is never shown as confirmed (`lib/control/audit.ts`).
 *
 * Who got control and who gave it up (A10) is merged in by time. Those rows say when control changed, never
 * until when somebody had it: losing it when a link ended or a browser moved on writes no row.
 */
import { KeyRound } from "lucide-react";
import Link from "next/link";

import { PersonName } from "@/components/control/person-name";
import { ErrorState } from "@/components/data/states";
import { Timestamp } from "@/components/data/values";
import type { ControlChange, Intervention } from "@/lib/api/types";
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

/** What a control change says, from its reason. */
function ChangeText({ change }: { change: ControlChange }) {
  const { controller, previous_controller: previous } = change;
  const name = (person: { display_name: string } | null) => (person ? <PersonName person={person} /> : <>Somebody</>);
  switch (change.reason) {
    case "joined":
      return <>{name(controller)} joined with a controller link and got control</>;
    case "taken":
      return previous ? (
        <>
          {name(controller)} took control from {name(previous)}, who was away
        </>
      ) : (
        <>{name(controller)} took control, which nobody had</>
      );
    case "handed_off":
      return (
        <>
          {name(previous)} handed control to {name(controller)}
        </>
      );
    case "released":
      return <>{name(previous)} gave up control</>;
  }
}

type Entry = { kind: "intervention"; at: string; row: Intervention } | { kind: "change"; at: string; change: ControlChange };

/** Interventions and control changes in time order; an intervention first when both have the same time. */
export function mergeByTime(rows: Intervention[], changes: ControlChange[]): Entry[] {
  const entries: Entry[] = [
    ...rows.map((row) => ({ kind: "intervention" as const, at: row.created_at, row })),
    ...changes.map((change) => ({ kind: "change" as const, at: change.changed_at, change })),
  ];
  // A stable sort keeps each list's own order for equal times.
  return entries.sort((a, b) => Date.parse(a.at) - Date.parse(b.at) || (a.kind === b.kind ? 0 : a.kind === "intervention" ? -1 : 1));
}

export function AuditTimeline({
  rows,
  total,
  changes = [],
  changesError = null,
  ended,
  newestFirst = false,
  eventHref,
}: {
  rows: Intervention[];
  /** How many rows the run has: more than `rows` when only a page is shown. */
  total: number;
  /** Who got control and who gave it up, oldest first. */
  changes?: ControlChange[];
  /** Loading the control changes failed: the interventions are still shown, with that said. */
  changesError?: unknown;
  ended: boolean;
  /** For a list that is watched while it grows, where the newest entry would end up out of sight. */
  newestFirst?: boolean;
  /** Where the raw event with this seq is shown; without it the seq is plain text. */
  eventHref?: (seq: number) => string;
}) {
  const failedChanges = changesError ? (
    <ErrorState compact error={changesError} title="Who had control could not be loaded" />
  ) : null;
  if (rows.length === 0 && changes.length === 0) {
    return (
      <div className="flex flex-col gap-2">
        <p className="text-sm text-fg-muted">Nobody has paused, resumed or instructed this run.</p>
        {failedChanges}
      </div>
    );
  }
  const entries = mergeByTime(rows, changes);
  if (newestFirst) entries.reverse();
  return (
    <div className="flex flex-col gap-2">
      <ol className="flex flex-col">
        {entries.map((entry) => {
          if (entry.kind === "change") {
            const { change } = entry;
            return (
              <li key={`change-${change.ordinal}`} data-testid="control-change" data-reason={change.reason} className="flex gap-3 border-b border-line-subtle py-2.5 last:border-0">
                <KeyRound className="mt-0.5 size-4 shrink-0 text-fg-muted" aria-hidden="true" />
                <p className="min-w-0 text-sm text-fg-muted">
                  <ChangeText change={change} />, <Timestamp value={change.changed_at} />.
                </p>
              </li>
            );
          }
          const row = entry.row;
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
          Showing the first {rows.length} of {total} pauses, resumes and instructions.
        </p>
      )}
      {failedChanges}
    </div>
  );
}
