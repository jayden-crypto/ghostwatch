"use client";

/**
 * Who has control of a shared run, and how it changes hands (docs/MULTIPLAYER_PLAN.md, section 10, A10).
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
import type { ControlRequest, ID, ParticipantRef } from "@/lib/api/types";
import { countdown, type Offer } from "@/lib/live/handover";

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
  presentIds,
  busy,
  warnOnRelease,
  onHandOff,
  onNotNow,
  onRelease,
}: {
  /** Who is waiting for control, oldest first; not this person, and not those answered "Not now". */
  requests: ControlRequest[];
  /** Who is here now, or null when that isn't known (the last heartbeat failed). */
  presentIds: ReadonlySet<ID> | null;
  busy: boolean;
  /** Giving up control would leave the run held with nobody to resume it. */
  warnOnRelease: boolean;
  onHandOff: (to: ParticipantRef) => void;
  onNotNow: (request: ControlRequest) => void;
  onRelease: () => void;
}) {
  const [confirming, setConfirming] = useState(false);

  return (
    <div className="flex flex-col gap-2 text-sm">
      {requests.length > 0 && (
        <ol aria-label="Requests for control" className="flex flex-col gap-2">
          {requests.map((request) => {
            const here = presentIds?.has(request.participant.id) ?? false;
            return (
              <li key={request.participant.id} data-testid="control-request" className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <p className="min-w-0 text-fg-muted">
                  <PersonName person={request.participant} /> asked for control, <Timestamp value={request.requested_at} />.
                  {!here && " They aren't here right now, so control can't be handed to them."}
                </p>
                <div className="flex gap-2">
                  {here && (
                    <Button size="xs" variant="outline" disabled={busy} onClick={() => onHandOff(request.participant)}>
                      Hand off to {request.participant.display_name}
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

      {confirming ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 rounded-md border border-timed-out/40 bg-timed-out/5 px-3 py-2">
          <p className="min-w-0 flex-1">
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
