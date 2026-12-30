"use client";

/**
 * The control bar of a shared run (plan A5): its control state, who has control, and for that person
 * pause, resume and instruct (contract §13, §14). Below it, how far each instruction got.
 *
 * Only what is confirmed is shown: the state comes from `/share/control`, and nothing changes on screen
 * until it says so. `pause_requested` is not paused yet; the agent stops at its next checkpoint.
 * Who is here is shown beside the run (components/live/people-list). Taking control, asking for it, handing
 * it over and giving it up (A10) are components/control/handover, sent from here.
 */
import { ArrowUp, Check, Pause, Play } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";

import { ControlOffer, ControllerTools } from "@/components/control/handover";
import { PersonName } from "@/components/control/person-name";
import { ControlStateBadge, InterventionStatusBadge } from "@/components/data/badges";
import { ErrorState } from "@/components/data/states";
import { Duration, Timestamp } from "@/components/data/values";
import { Avatar } from "@/components/live/avatar";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { isApiError } from "@/lib/api/errors";
import { shareApi } from "@/lib/api/share-client";
import type { ID, Intervention, InterventionCreateBody, ParticipantRef, RunControl, ShareSession } from "@/lib/api/types";
import type { Silence } from "@/lib/live/agent-silence";
import { allows, controllerNamed, newRequestId, refusal, stagesOf, standingOf, stateNote, unanswered } from "@/lib/live/control";
import { offerOf, shownRequests, type Lease, type Present } from "@/lib/live/handover";
import { cn } from "@/lib/utils";

/** The longest instruction the contract accepts. */
export const INSTRUCTION_MAX = 2_000;

interface Attempt {
  body: InterventionCreateBody;
  sending: boolean;
  error: unknown;
}

type HandoverOp = { op: "request" } | { op: "hand_off"; to: ParticipantRef } | { op: "release" };

interface HandoverAttempt {
  op: HandoverOp;
  sending: boolean;
  error: unknown;
}

const sendHandover = (op: HandoverOp): Promise<RunControl> =>
  op.op === "request" ? shareApi.requestControl() : op.op === "hand_off" ? shareApi.handOff(op.to.id) : shareApi.releaseControl();

/** Whether `control` shows that a request went through. When it was sent, the opposite was true. */
function isDone(op: HandoverOp, youId: ID, control: RunControl): boolean {
  const has = control.controller?.id;
  return op.op === "request" ? has === youId : op.op === "release" ? has !== youId : has === op.to.id;
}

/** Why taking, asking for, handing over or giving up control was refused. */
function handoverRefusal(error: unknown, op: HandoverOp): ReactNode {
  if (!isApiError(error)) return refusal(error);
  if (unanswered(error)) return "No answer from the server, so it may or may not have arrived. Trying again is safe.";
  const controller = controllerNamed(error.details);
  switch (error.code) {
    case "not_in_control":
      return controller ? (
        <>
          You don&apos;t have control any more: <PersonName person={controller} /> has it.
        </>
      ) : (
        "You don't have control any more: nobody has it."
      );
    case "conflict":
      return op.op === "hand_off" ? (
        <>
          <PersonName person={op.to} /> can&apos;t have control any more: their link has ended, or they joined through another link.
        </>
      ) : (
        "Your link has ended, or this browser has joined through another link since."
      );
    case "not_found":
      return op.op === "hand_off" ? (
        <>
          <PersonName person={op.to} /> is no longer on this run.
        </>
      ) : (
        refusal(error)
      );
    case "forbidden":
      return "A viewer link can't have control of the run.";
    default:
      return refusal(error);
  }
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
  onControl,
  silence,
  lease,
  present,
  onCheckAway,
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
  /** `/share/control` as a request about control answered it: show it now, then refetch. */
  onControl: (control: RunControl) => void;
  /** The agent has not asked for requests for a while (lib/live/agent-silence); null when it has. */
  silence: Silence | null;
  /** The newest heartbeat answer's lease, while it is about the controller `control` names. */
  lease: Lease | null;
  /** Who is here, by the newest heartbeat answer, or null when that isn't known. */
  present: Present | null;
  /** The lease of the answer that arrived at `receivedAt` ran out on this page's count: ask again. */
  onCheckAway: (receivedAt: number) => void;
}) {
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [handover, setHandover] = useState<HandoverAttempt | null>(null);
  /** Requests answered "Not now", by who asked and when: hidden until they ask again. */
  const [dismissed, setDismissed] = useState<ReadonlyMap<ID, string>>(new Map());
  const [text, setText] = useState("");
  const pausedSince = !ended && control?.state === "paused" ? control.paused_since : null;
  const counting = !ended && lease !== null && lease.ms !== null && lease.ms > 0;
  const now = useNowWhile(pausedSince !== null || counting);
  const offer =
    control && !ended && control.state !== null
      ? offerOf({ youId: session.participant.id, role: session.participant.role, control, lease, now })
      : ({ kind: "none" } as const);
  const checkingSince = offer.kind === "checking" ? lease?.receivedAt : undefined;
  useEffect(() => {
    if (checkingSince !== undefined) onCheckAway(checkingSince);
  }, [checkingSince, onCheckAway]);

  const section = useRef<HTMLElement>(null);
  const focused = useRef<Element | null>(null);
  /** What had the keyboard went away (the run ended, control changed hands): stay here, not at the top of the page. */
  useLayoutEffect(() => {
    if (focused.current?.isConnected !== false || document.activeElement !== document.body) return;
    focused.current = null;
    section.current?.focus({ preventScroll: true });
  });

  if (!control) {
    return controlError ? (
      <ErrorState compact error={controlError} onRetry={onRetryControl} title="Run control could not be loaded" />
    ) : null;
  }
  if (!control.controllable || control.state === null) return null;

  const state = control.state;
  const standing = standingOf(session, control);
  // Its answer was lost, but the run's control says it went through: nothing left to try again.
  if (handover && !handover.sending && unanswered(handover.error) && isDone(handover.op, session.participant.id, control)) {
    setHandover(null);
  }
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

  async function changeHands(op: HandoverOp) {
    const retry = handover !== null && !handover.sending && unanswered(handover.error) && handover.op.op === op.op;
    setHandover({ op, sending: true, error: null });
    try {
      const answer = await sendHandover(op);
      setHandover(null);
      onControl(answer);
    } catch (error) {
      // A retry of a hand-off or a release whose first answer was lost: it went through, so there is nothing to say.
      if (retry && op.op !== "request" && isApiError(error) && error.code === "not_in_control") {
        setHandover(null);
        onSent();
        return;
      }
      setHandover({ op, sending: false, error });
      if (!unanswered(error)) onSent();
    }
  }
  const handing = handover?.sending ?? false;
  const handoverFailed = handover && !handover.sending ? handover : null;

  /** A request that got no answer is sent again with its id, so it can't count twice. */
  const retryOf = (matches: (body: InterventionCreateBody) => boolean) =>
    failed && unanswered(failed.error) && matches(failed.body) ? failed.body : null;

  const act = (action: "pause" | "resume") =>
    void send(retryOf((body) => body.action === action) ?? { action, text: null, client_request_id: newRequestId() });

  const instruct = (event: FormEvent) => {
    event.preventDefault();
    const trimmed = text.trim();
    if (!trimmed || sending) return;
    void send(
      retryOf((body) => body.action === "instruct" && body.text === trimmed) ?? {
        action: "instruct",
        text: trimmed,
        client_request_id: newRequestId(),
      },
    );
  };

  /** Enter sends, as in a chat. On a phone it stays a line break: there the button is within reach of the thumb. */
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    if (window.matchMedia("(pointer: coarse)").matches) return;
    event.preventDefault();
    event.currentTarget.form?.requestSubmit();
  };

  const note = ended ? null : stateNote(control);
  const inControl = !ended && standing === "in_control";

  return (
    <section
      ref={section}
      aria-label="Run control"
      tabIndex={-1}
      onFocus={(event) => (focused.current = event.target)}
      onBlur={() => (focused.current = null)}
      className="mx-auto flex w-full max-w-3xl flex-col gap-2.5 outline-none"
    >
      {instructionsError ? (
        <ErrorState compact error={instructionsError} onRetry={onRetryInstructions} title="Instructions could not be loaded" />
      ) : (
        instructions.length > 0 && <Instructions rows={instructions} youId={session.participant.id} />
      )}

      <div className="flex max-h-[55dvh] flex-col gap-3 overflow-y-auto rounded-[20px] border border-line bg-surface p-3 shadow-[0_16px_44px_#00000073]">
        <div className="flex flex-wrap items-center gap-3">
          <Avatar name={ended ? null : (control.controller?.display_name ?? null)} className="size-8.5 text-13" />
          <div className="flex min-w-0 flex-1 basis-52 flex-col gap-0.5">
            {/* A status: others change it too, so a screen reader has to say when the run is paused or control changes hands. */}
            <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-sm">
              <h2 className="sr-only">Control</h2>
              {!ended && <ControlStateBadge state={state} className="font-semibold" />}
              <p className="min-w-0 text-fg-muted">
                {ended ? (
                  // Now it is whoever had it last. Null can also mean that their link has ended since, so that says nothing.
                  control.controller && <>{standing === "in_control" ? "You" : nameOf(control.controller)} had control last.</>
                ) : standing === "in_control" ? (
                  <>You have control.</>
                ) : control.controller ? (
                  <>{nameOf(control.controller)} has control.</>
                ) : (
                  <>Nobody has control right now.</>
                )}
              </p>
              {ended && (
                <p className="basis-full text-fg-muted">
                  The run has ended, so it can&apos;t be paused or instructed any more.
                  {control.paused_ms > 0 && (
                    <>
                      {" "}
                      It was paused for <Duration ms={control.paused_ms} /> in all.
                    </>
                  )}
                </p>
              )}
            </div>
            {!ended && note && (
              <p data-testid="control-note" className="text-sm text-fg wrap-anywhere">
                {note}
                {pausedSince !== null && (
                  <span className="text-fg-muted">
                    {" "}
                    Held for <Duration ms={Math.max(0, now - Date.parse(pausedSince))} />.
                  </span>
                )}
              </p>
            )}
          </div>
          {inControl && (
            <div className="flex gap-2">
              <Button variant="outline" className="px-3.5" disabled={sending || !allows("pause", state)} onClick={() => act("pause")}>
                <Pause aria-hidden="true" className="fill-current" />
                Pause
              </Button>
              <Button
                variant={allows("resume", state) ? "default" : "outline"}
                className="px-3.5"
                disabled={sending || !allows("resume", state)}
                onClick={() => act("resume")}
              >
                <Play aria-hidden="true" className="fill-current" />
                Resume
              </Button>
            </div>
          )}
        </div>

        {ended && text.trim() && (
          <div className="text-sm">
            {/* Its request may still be on the way or lost, so this doesn't say that it was not sent. */}
            <p className="text-fg-muted">Still in the box when the run ended:</p>
            <p className="whitespace-pre-wrap break-words">{text.trim()}</p>
          </div>
        )}

        {!ended && silence && (
          <p data-testid="agent-silent" className="text-sm text-timed-out">
            {silence.lastPollAt === null ? (
              <>The agent hasn&apos;t checked for requests yet.</>
            ) : (
              <>
                The agent hasn&apos;t checked for requests for at least <Duration ms={silence.ms} /> (last at{" "}
                <Timestamp value={silence.lastPollAt} mode="time" /> UTC).
              </>
            )}{" "}
            It normally does about once a second. Until it does, nothing sent from here reaches it.
          </p>
        )}

        {!ended && standing === "viewer" && (
          <p className="text-sm text-fg-muted">
            You&apos;re watching with a viewer link. Only the person with control can pause, resume or instruct the run.
          </p>
        )}
        {!ended && standing === "not_in_control" && (
          <ControlOffer offer={offer} busy={handing} onRequest={() => void changeHands({ op: "request" })} />
        )}

        {handoverFailed && (
          <div role="alert" className="flex flex-wrap items-center gap-3 rounded-md border border-failed/40 bg-failed/5 px-3 py-2 text-sm">
            <p className="min-w-0 flex-1">{handoverRefusal(handoverFailed.error, handoverFailed.op)}</p>
            {unanswered(handoverFailed.error) && !ended && (
              <Button size="xs" variant="outline" onClick={() => void changeHands(handoverFailed.op)}>
                Try again
              </Button>
            )}
            <Button size="xs" variant="ghost" onClick={() => setHandover(null)}>
              Dismiss
            </Button>
          </div>
        )}

        {failed && (
          <div role="alert" className="flex flex-wrap items-center gap-3 rounded-md border border-failed/40 bg-failed/5 px-3 py-2 text-sm">
            <p className="min-w-0 flex-1">{refusal(failed.error)}</p>
            {unanswered(failed.error) && inControl && (
              <Button size="xs" variant="outline" onClick={() => void send(failed.body)}>
                Try again
              </Button>
            )}
            <Button size="xs" variant="ghost" onClick={() => setAttempt(null)}>
              Dismiss
            </Button>
          </div>
        )}

        {inControl && (
          <form
            onSubmit={instruct}
            className="flex items-end gap-1.5 rounded-xl border border-transparent bg-raised p-1 focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/50"
          >
            <label htmlFor="instruction" className="sr-only">
              Instruction for the agent
            </label>
            <Textarea
              id="instruction"
              rows={1}
              value={text}
              maxLength={INSTRUCTION_MAX}
              onChange={(event) => setText(event.target.value)}
              onKeyDown={onKeyDown}
              placeholder="Instruct the agent"
              className="max-h-32 min-h-9 min-w-0 flex-1 resize-none border-0 bg-transparent py-1.5 focus-visible:ring-0 dark:bg-transparent"
            />
            <Button type="submit" size="icon" aria-label="Send instruction" title="Send instruction" className="mb-0.5 rounded-full" disabled={sending || !text.trim()}>
              <ArrowUp aria-hidden="true" />
            </Button>
          </form>
        )}

        {inControl && (
          <ControllerTools
            {...shownRequests(control, session.participant.id, dismissed)}
            present={present}
            busy={handing}
            warnOnRelease={allows("resume", state)}
            onHandOff={(to) => void changeHands({ op: "hand_off", to })}
            onNotNow={(request) => setDismissed((now) => new Map(now).set(request.participant.id, request.requested_at))}
            onShowHidden={() => setDismissed(new Map())}
            onRelease={() => void changeHands({ op: "release" })}
          />
        )}
      </div>
    </section>
  );
}

/** What people told the agent, as in a chat: yours on the right in white, and the newest at the bottom, in view. */
function Instructions({ rows, youId }: { rows: Intervention[]; youId: ID }) {
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [rows.length]);
  return (
    <div ref={list} role="group" aria-labelledby="instructions-heading" tabIndex={0} className="max-h-[26dvh] overflow-y-auto rounded-md px-1">
      <h2 id="instructions-heading" className="sr-only">
        Instructions
      </h2>
      <ol className="flex flex-col gap-2.5">
        {rows.map((row) => {
          const mine = row.actor.id === youId;
          return (
            <li key={row.id} data-testid="instruction" className={cn("flex max-w-[85%] flex-col gap-1 text-sm", mine ? "items-end self-end" : "items-start self-start")}>
              <p
                className={cn(
                  "max-w-full whitespace-pre-wrap rounded-[17px] px-3.5 py-1.5 wrap-anywhere",
                  mine ? "bg-primary text-primary-foreground" : "bg-raised text-fg",
                )}
              >
                {row.text}
              </p>
              <div className={cn("flex flex-wrap items-center gap-x-3 gap-y-0.5 px-1.5 text-xs text-fg-subtle", mine && "justify-end")}>
                <span>
                  From {nameOf(row.actor)}, <Timestamp value={row.created_at} />
                </span>
                {row.status === "cancelled" || row.status === "not_applied" ? (
                  <InterventionStatusBadge status={row.status} />
                ) : (
                  <ol aria-label="Progress" className="flex flex-wrap items-center gap-x-2.5">
                    {stagesOf(row).map((stage) => (
                      <li
                        key={stage.label}
                        data-reached={stage.at !== null || undefined}
                        title={stage.at ? `${stage.hint} ${new Date(stage.at).toISOString()}` : `Not yet: ${stage.hint.toLowerCase()}`}
                        className={cn("inline-flex items-center gap-1", stage.at ? "text-completed" : "text-fg-subtle")}
                      >
                        {stage.at && <Check className="size-3" aria-hidden="true" />}
                        {stage.label}
                        <span className="sr-only">{stage.at ? " (done)" : " (not yet)"}</span>
                      </li>
                    ))}
                  </ol>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
