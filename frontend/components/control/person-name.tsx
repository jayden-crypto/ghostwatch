/**
 * A name somebody typed when joining a shared run. Nobody checks it (contract §14, "Names are not
 * verified"), so it is always shown with that said. Used by /live and the dashboard alike: no data hooks.
 */
export function PersonName({ person }: { person: { display_name: string } }) {
  return (
    <>
      <span className="text-fg">{person.display_name}</span> <span className="text-fg-subtle">(name not verified)</span>
    </>
  );
}
