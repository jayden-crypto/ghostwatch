"use client";

/**
 * Who has control of a shared run, and how it changes hands (A10; docs/API.md, "Who has control").
 * Presentational, with no data hooks, so a later page can lay it out differently: the caller sends the
 * requests and passes what `/share/control` and the heartbeat said (lib/live/handover).
 *
 * - `ControlOffer` is for somebody with a controller link who doesn't have control: take it, or ask.
 * - `ControllerTools` is for the person with control: the requests, handing over, and giving it up.
 */
import { useState } from "react";

import { PersonName } from "@/components/control/person-name";
import { Timestamp } from "@/components/data/values";
import { Button } from "@/components/ui/button";
import type { ControlRequest, ParticipantRef } from "@/lib/api/types";
import { askerHere, countdown, type Offer, type Present } from "@/lib/live/handover";

export function ControlOffer({ offer, busy, onRequest }: { offer: Offer; busy: boolean; onRequest: () => void }) {
  if (offer.kind === "none") return null;
  const button = (label: string) => (
    <Button size="sm" variant="outline" disabled={busy} onClick={onRequest}>
      {label}
    </Button>
  );

  if (offer.kind === "take") {
    return (
      <div data-testid="control-offer" data-offer="take" className="flex flex-wrap items-center gap-3 text-sm">
        <p className="text-fg-muted">
          {offer.away ? (
            <>
              <PersonName person={offer.away} /> is away. You can take control.
            </>
          ) : (
            <>Nobody has control. You can take it.</>
          )}
        </p>
        {button("Take control")}
      </div>
    );
  }

  const asked = offer.asked ? (
    <p className="text-fg-muted">
      You asked for control. <PersonName person={offer.controller} /> can hand it to you.
    </p>
  ) : null;

  if (offer.kind === "checking") {
    return (
      <div data-testid="control-offer" data-offer="checking" className="flex flex-col gap-1 text-sm">
        <p className="text-fg-muted">
          <PersonName person={offer.controller} /> may be away. Checking…
        </p>
        {asked}
      </div>
    );
  }

  return (
    <div data-testid="control-offer" data-offer="ask" className="flex flex-col gap-2 text-sm">
      {offer.mayBeAwayInMs !== null && (
        <p className="text-fg-muted">
          <PersonName person={offer.controller} /> may be away. You can take control in{" "}
          <span className="num text-fg">{countdown(offer.mayBeAwayInMs)}</span>.
        </p>
      )}
      {asked ?? (
        <div className="flex flex-wrap items-center gap-3">
          <p className="text-fg-muted">Only the person with control can pause, resume or instruct the run.</p>
          {button("Ask for control")}
        </div>
      )}
    </div>
  );
}

export function ControllerTools({
  requests,
  hidden,
  present,
  busy,
  warnOnRelease,
  onHandOff,
  onNotNow,
  onShowHidden,
  onRelease,
}: {
  /** Who is waiting for control, oldest first; not this person, and not those answered "Not now". */
  requests: ControlRequest[];
  /** How many requests were answered "Not now" and are hidden. */
  hidden: number;
  /** Who is here, by the newest heartbeat answer, or null when that isn't known (the last heartbeat failed). */
  present: Present | null;
  busy: boolean;
  /** Giving up control would leave the run held with nobody to resume it. */
  warnOnRelease: boolean;
  onHandOff: (to: ParticipantRef) => void;
  onNotNow: (request: ControlRequest) => void;
  onShowHidden: () => void;
  onRelease: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  // The warning is about a held run: once it isn't held, there is nothing to confirm.
  if (confirming && !warnOnRelease) setConfirming(false);

  return (
    <div className="flex flex-col gap-2 text-sm">
      {/* Always there, so that a screen reader says a new request. Not the list itself: its times change all the time. */}
      <p role="status" className="sr-only">
        {requests.length > 0 && (
          <>
            Asking for control:{" "}
            {requests.map(({ participant }, index) => (
              <span key={participant.id}>
                {index > 0 && ", "}
                <PersonName person={participant} />
              </span>
            ))}
          </>
        )}
      </p>
      {requests.length > 0 && (
        <ol aria-label="Requests for control" className="flex flex-col gap-2">
          {requests.map((request) => {
            const away = askerHere(request, present) === false;
            return (
              <li key={request.participant.id} data-testid="control-request" className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <p className="min-w-0 text-fg-muted">
                  <PersonName person={request.participant} /> asked for control, <Timestamp value={request.requested_at} />.
                  {away && " They aren't here right now, so control can't be handed to them."}
                </p>
                <div className="flex max-w-full flex-wrap gap-2">
                  {!away && (
                    <Button
                      size="xs"
                      variant="outline"
                      className="h-auto min-h-6 max-w-full whitespace-normal"
                      disabled={busy}
                      onClick={() => onHandOff(request.participant)}
                    >
                      <span className="min-w-0">
                        Hand off to <bdi className="wrap-anywhere">{request.participant.display_name}</bdi>
                      </span>
                    </Button>
                  )}
                  <Button size="xs" variant="ghost" onClick={() => onNotNow(request)}>
                    Not now
                  </Button>
                </div>
              </li>
            );
          })}
        </ol>
      )}
      {hidden > 0 && (
        <p className="flex flex-wrap items-center gap-x-3 text-fg-muted">
          {hidden === 1 ? "1 request hidden." : `${hidden} requests hidden.`}
          <Button size="xs" variant="ghost" onClick={onShowHidden}>
            Show
          </Button>
        </p>
      )}

      {confirming ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 rounded-md border border-timed-out/40 bg-timed-out/5 px-3 py-2">
          <p className="min-w-48 flex-1">
            The run is held. If you give up control, nobody can resume it until somebody takes control.
          </p>
          <Button
            size="xs"
            variant="outline"
            disabled={busy}
            onClick={() => {
              setConfirming(false);
              onRelease();
            }}
          >
            Give up control
          </Button>
          <Button size="xs" variant="ghost" onClick={() => setConfirming(false)}>
            Keep control
          </Button>
        </div>
      ) : (
        <div>
          <Button size="xs" variant="ghost" disabled={busy} onClick={() => (warnOnRelease ? setConfirming(true) : onRelease())}>
            Give up control
          </Button>
        </div>
      )}
    </div>
  );
}
