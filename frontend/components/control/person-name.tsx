/**
 * A name somebody typed when joining a shared run. Nobody checks it (contract §14, "Names are not
 * verified"), so it is always shown with that said. `<bdi>` keeps a right-to-left name from reordering the
 * words after it. Used by /live and the dashboard alike: no data hooks.
 */
export function PersonName({ person }: { person: { display_name: string } }) {
  return (
    <>
      <bdi className="text-fg">{person.display_name}</bdi> <span className="text-fg-subtle">(name not verified)</span>
    </>
  );
}
