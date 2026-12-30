/**
 * Who is on a shared run right now, as the list beside it: in the order they joined, with who has control and
 * what kind of link each of them has. The same facts as components/control/people-here, which the dashboard shows
 * in one line, and read out as the same sentence. Decided by participant id, never by name.
 */
import { Avatar } from "@/components/live/avatar";
import type { ID, ParticipantRef } from "@/lib/api/types";

export function PeopleList({ people, controllerId, youId }: { people: ParticipantRef[]; controllerId: ID | null; youId: ID }) {
  if (people.length === 0) return null;
  return (
    <div data-testid="people-here">
      <h2 className="text-xs font-semibold text-fg-muted">
        Here now <span className="font-normal text-fg-subtle">(names not verified)</span>
        <span className="sr-only">: </span>
      </h2>
      <ul className="mt-1.5 flex flex-col">
        {people.map((person, index) => {
          const you = person.id === youId;
          const control = person.id === controllerId;
          return (
            <li key={person.id} className="flex min-h-11 items-center gap-2.5 py-1 text-sm leading-tight">
              {index > 0 && <span className="sr-only"> · </span>}
              <Avatar name={person.display_name} here control={control} />
              <span
                // Drawn by CSS: what matters to a listener is who has control, and that is in the text.
                data-link={control ? undefined : person.role === "controller" ? "Controller link" : "Viewer link"}
                className="min-w-0 data-link:after:block data-link:after:text-13 data-link:after:text-fg-subtle data-link:after:content-[attr(data-link)]"
              >
                <bdi className={you ? "block font-medium first-letter:uppercase" : "block font-medium wrap-anywhere"}>
                  {you ? "you" : person.display_name}
                </bdi>
                {control && (
                  <span className="block text-13 text-fg-muted first-letter:uppercase">
                    <span className="sr-only"> (</span>
                    {you ? "have" : "has"} control
                    <span className="sr-only">)</span>
                  </span>
                )}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
