"use client";

/**
 * Who is on a shared run right now, in the order they joined: `Here now (names not verified): Dana (has
 * control) · Sam · you`. Used by /live and the dashboard alike, so it has no data hooks and does not care
 * where it sits. "has control" and "you" are decided by participant id, never by name or role.
 *
 * After MAX_SHOWN names the rest fold into "+N more", which opens the full list. The controller and "you"
 * always stay visible.
 */
import { useState } from "react";

import type { ID, ParticipantRef } from "@/lib/api/types";

export const MAX_SHOWN = 5;

export interface PeopleHereProps {
  people: ParticipantRef[];
  /** Who has control, or null when nobody does or it shouldn't be said (a run that has ended). */
  controllerId: ID | null;
  /** This browser's participant, or null on the dashboard. */
  youId: ID | null;
}

/** The people shown before "+N more": the controller and you first, then the rest in join order. */
export function shownPeople(people: ParticipantRef[], keep: (ID | null)[]): ParticipantRef[] {
  if (people.length <= MAX_SHOWN) return people;
  const kept = new Set(keep.filter((id): id is ID => id !== null && people.some((person) => person.id === id)));
  for (const person of people) {
    if (kept.size >= MAX_SHOWN) break;
    kept.add(person.id);
  }
  return people.filter((person) => kept.has(person.id));
}

export function PeopleHere({ people, controllerId, youId }: PeopleHereProps) {
  const [open, setOpen] = useState(false);
  if (people.length === 0) return null;
  const shown = open ? people : shownPeople(people, [controllerId, youId]);
  const hidden = people.length - shown.length;

  return (
    <p className="text-sm text-fg-muted" data-testid="people-here">
      <span className="text-fg-subtle">Here now (names not verified):</span>{" "}
      {shown.map((person, index) => {
        const you = person.id === youId;
        const control = person.id === controllerId;
        return (
          <span key={person.id}>
            {index > 0 && <span className="text-fg-subtle"> · </span>}
            <span className="text-fg wrap-anywhere">{you ? "you" : person.display_name}</span>
            {control && <span className="text-fg-subtle"> ({you ? "have" : "has"} control)</span>}
          </span>
        );
      })}
      {hidden > 0 && (
        <>
          <span className="text-fg-subtle"> · </span>
          <button type="button" className="text-fg underline underline-offset-2" onClick={() => setOpen(true)}>
            +{hidden} more
          </button>
        </>
      )}
    </p>
  );
}
