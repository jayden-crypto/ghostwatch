/**
 * The round initial next to a name on a shared run. Decoration: the name is always written beside it, so it is
 * hidden from screen readers, and the letter is drawn by CSS so that it doesn't get into copied text.
 */
import { cn } from "@/lib/utils";

const initialOf = (name: string) => (Array.from(name.trim())[0] ?? "?").toUpperCase();

export function Avatar({ name, here = false, control = false, className }: { name: string | null; here?: boolean; control?: boolean; className?: string }) {
  return (
    <span
      aria-hidden="true"
      data-initial={name === null ? "–" : initialOf(name)}
      className={cn(
        "relative inline-grid size-7 shrink-0 place-items-center rounded-full bg-avatar text-[11.5px] font-semibold text-white before:content-[attr(data-initial)]",
        control && "ring-2 ring-fg",
        className,
      )}
    >
      {here && <span data-here-dot className="absolute -right-0.5 -bottom-0.5 size-2.5 rounded-full bg-here ring-2 ring-desk" />}
    </span>
  );
}
