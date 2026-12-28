"use client";

/**
 * The control bar of a shared run (plan A5): its control state, who has control, and for that person
 * pause, resume and instruct (contract §13, §14). Below it, how far each instruction got.
 *
 * Only what is confirmed is shown: the state comes from `/share/control`, and nothing changes on screen
 * until it says so. `pause_requested` is not paused yet; the agent stops at its next checkpoint.
 * Who is here is shown above it (components/control/people-here). Taking control and handing it over
 * are M2 (A10) and not built yet.
 */
import { useEffect, useState, type FormEvent } from "react";

import { PersonName } from "@/components/control/person-name";
import { ControlStateBadge, InterventionStatusBadge } from "@/components/data/badges";
import { ErrorState } from "@/components/data/states";
import { Duration, Timestamp } from "@/components/data/values";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { shareApi } from "@/lib/api/share-client";
import type { Intervention, InterventionCreateBody, RunControl, ShareSession } from "@/lib/api/types";
import { allows, newRequestId, refusal, stagesOf, standingOf, stateNote, unanswered } from "@/lib/live/control";
import { cn } from "@/lib/utils";

/** The longest instruction the contract accepts. */
export const INSTRUCTION_MAX = 2_000;

interface Attempt {
  body: InterventionCreateBody;
  sending: boolean;
  error: unknown;
}

function useNowWhile(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1_000);
    return () => clearInterval(timer);
  }, [active]);
  return now;
}

const nameOf = (person: { display_name: string }) => <PersonName person={person} />;

export function ControlBar({
  session,
  control,
  controlError,
  onRetryControl,
  instructions,
  instructionsError,
  onRetryInstructions,
  ended,
  onSent,
}: {
  session: ShareSession;
  control: RunControl | undefined;
  controlError: unknown;
  onRetryControl: () => void;
  instructions: Intervention[];
  /** Loading the interventions failed, and none are shown: not the same as there being none. */
  instructionsError: unknown;
  onRetryInstructions: () => void;
  /** The run has ended, by its execution status. That wins over whatever `control.state` says. */
  ended: boolean;
  /** A request was answered (accepted or refused): control and interventions should be refetched. */
  onSent: () => void;
}) {
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [text, setText] = useState("");
  const pausedSince = !ended && control?.state === "paused" ? control.paused_since : null;
  const now = useNowWhile(pausedSince !== null);

  if (!control) {
    return controlError ? (
      <ErrorState compact error={controlError} onRetry={onRetryControl} title="Run control could not be loaded" />
    ) : null;
  }
  if (!control.controllable || control.state === null) return null;

  const state = control.state;
  const standing = standingOf(session, control);
  const sending = attempt?.sending ?? false;
  const failed = attempt && !attempt.sending ? attempt : null;

  async function send(body: InterventionCreateBody) {
    setAttempt({ body, sending: true, error: null });
    try {
      await shareApi.createIntervention(body);
      setAttempt(null);
      // Clear the box only if it still holds what was sent: it stays editable while sending.
      if (body.action === "instruct") setText((now) => (now.trim() === body.text ? "" : now));
      onSent();
    } catch (error) {
      setAttempt({ body, sending: false, error });
      // A refusal means the state moved or control did: show what is true now.
      if (!unanswered(error)) onSent();
    }
  }

  /** A request that got no answer is sent again with its id, so it can't count twice. */
  const retryOf = (matches: (body: InterventionCreateBody) => boolean) =>
    failed && unanswered(failed.error) && matches(failed.body) ? failed.body : null;

  const act = (action: "pause" | "resume") =>
    void send(retryOf((body) => body.action === action) ?? { action, text: null, client_request_id: newRequestId() });

  const instruct = (event: FormEvent) => {
    event.preventDefault();
    const trimmed = text.trim();
    if (!trimmed) return;
    void send(
      retryOf((body) => body.action === "instruct" && body.text === trimmed) ?? {
        action: "instruct",
        text: trimmed,
        client_request_id: newRequestId(),
      },
    );
  };

  const note = ended ? null : stateNote(control);

  return (
    <section aria-label="Run control" className="flex flex-col gap-3 rounded-md border border-line p-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <h2 className="font-medium">Control</h2>
        {!ended && <ControlStateBadge state={state} />}
        <p className="text-fg-muted">
          {standing === "in_control" ? (
            <>You have control.</>
          ) : control.controller ? (
            <>{nameOf(control.controller)} has control.</>
          ) : (
            <>Nobody has control right now.</>
          )}
        </p>
      </div>

      {ended ? (
        <p className="text-sm text-fg-muted">
          The run has ended, so it can&apos;t be paused or instructed any more.
          {control.paused_ms > 0 && (
            <>
              {" "}
              It was paused for <Duration ms={control.paused_ms} /> in all.
            </>
          )}
        </p>
      ) : (
        note && (
          <p data-testid="control-note" className="text-sm text-fg">
            {note}
            {pausedSince !== null && (
              <span className="text-fg-muted">
                {" "}
                Held for <Duration ms={Math.max(0, now - Date.parse(pausedSince))} />.
              </span>
            )}
          </p>
        )
      )}

      {!ended && standing === "viewer" && (
        <p className="text-sm text-fg-muted">
          You&apos;re watching with a viewer link. Only the person with control can pause, resume or instruct the run.
        </p>
      )}
      {!ended && standing === "not_in_control" && (
        <p className="text-sm text-fg-muted">Only the person with control can pause, resume or instruct the run. Taking over control isn&apos;t implemented yet.</p>
      )}

      {!ended && standing === "in_control" && (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" disabled={sending || !allows("pause", state)} onClick={() => act("pause")}>
              Pause
            </Button>
            <Button size="sm" variant="outline" disabled={sending || !allows("resume", state)} onClick={() => act("resume")}>
              Resume
            </Button>
          </div>
          <form onSubmit={instruct} className="flex flex-col gap-2">
            <label htmlFor="instruction" className="text-sm text-fg-muted">
              Instruction for the agent
            </label>
            <Textarea
              id="instruction"
              value={text}
              maxLength={INSTRUCTION_MAX}
              onChange={(event) => setText(event.target.value)}
              placeholder="The agent reads it at its next checkpoint."
              className="min-h-16"
            />
            <div className="flex items-center gap-3">
              <Button type="submit" size="sm" disabled={sending || !text.trim()}>
                Send instruction
              </Button>
              {sending && <span className="text-xs text-fg-muted">Sending…</span>}
            </div>
          </form>
        </div>
      )}

      {failed && (
        <div role="alert" className="flex flex-wrap items-center gap-3 rounded-md border border-failed/40 bg-failed/5 px-3 py-2 text-sm">
          <p className="min-w-0 flex-1">{refusal(failed.error)}</p>
          {unanswered(failed.error) && !ended && standing === "in_control" && (
            <Button size="xs" variant="outline" onClick={() => void send(failed.body)}>
              Try again
            </Button>
          )}
          <Button size="xs" variant="ghost" onClick={() => setAttempt(null)}>
            Dismiss
          </Button>
        </div>
      )}

      {instructionsError ? (
        <ErrorState compact error={instructionsError} onRetry={onRetryInstructions} title="Instructions could not be loaded" />
      ) : (
        instructions.length > 0 && <Instructions rows={instructions} />
      )}
    </section>
  );
}

function Instructions({ rows }: { rows: Intervention[] }) {
  return (
    <div className="flex flex-col gap-2 border-t border-line-subtle pt-3">
      <h3 className="text-sm font-medium">Instructions</h3>
      <ol className="flex flex-col gap-2">
        {rows.map((row) => (
          <li key={row.id} data-testid="instruction" className="flex flex-col gap-1 text-sm">
            <p className="break-words">{row.text}</p>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-muted">
              <span>
                From {nameOf(row.actor)}, <Timestamp value={row.created_at} />
              </span>
              {row.status === "cancelled" || row.status === "not_applied" ? (
                <InterventionStatusBadge status={row.status} />
              ) : (
                <ol aria-label="Progress" className="flex flex-wrap items-center gap-2">
                  {stagesOf(row).map((stage) => (
                    <li
                      key={stage.label}
                      data-reached={stage.at !== null || undefined}
                      title={stage.at ? `${stage.hint} ${new Date(stage.at).toISOString()}` : `Not yet: ${stage.hint.toLowerCase()}`}
                      className={cn("rounded-sm border px-1.5 py-0.5", stage.at ? "border-completed/50 text-completed" : "border-line text-fg-subtle")}
                    >
                      {stage.label}
                      <span className="sr-only">{stage.at ? " (done)" : " (not yet)"}</span>
                    </li>
                  ))}
                </ol>
              )}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
