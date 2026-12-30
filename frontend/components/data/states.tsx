/** Error and loading states shared by every data view. */
import { CircleAlert, RotateCw } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { TONE_TEXT, type Tone } from "@/lib/enums";
import { cn } from "@/lib/utils";

/**
 * A failed request: the API's own message, its error code, and a way to try again.
 * The message is shown as received; nothing here guesses at a cause.
 */
export function ErrorState({
  error,
  onRetry,
  title = "This could not be loaded",
  className,
  compact = false,
  isPage = false,
}: {
  error: unknown;
  onRetry?: () => void;
  title?: string;
  className?: string;
  /** For panels inside a page: less padding, no border. */
  compact?: boolean;
  /** This is all the page shows, so the title is the page's heading. */
  isPage?: boolean;
}) {
  const Title = isPage ? "h1" : "p";
  const code = isApiError(error) ? error.code : null;
  const status = isApiError(error) ? error.status : null;
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-col items-center gap-3 text-center",
        compact ? "px-4 py-8" : "rounded-lg border border-failed/30 px-6 py-12",
        className,
      )}
    >
      <CircleAlert className="size-5 text-failed" strokeWidth={1.5} aria-hidden="true" />
      <div className="max-w-lg">
        <Title className="text-sm font-medium">{title}</Title>
        <p className="mt-1 text-fg-muted">{errorMessage(error)}</p>
        {code && (
          <p className="mt-2 font-mono text-xs text-fg-subtle">
            {code}
            {status !== null && ` · HTTP ${status}`}
          </p>
        )}
      </div>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          <RotateCw aria-hidden="true" />
          Retry
        </Button>
      )}
    </div>
  );
}

/** A quiet marker that data on screen is being refreshed. */
export function Refreshing({ active }: { active: boolean }) {
  return (
    <span aria-live="polite" className={cn("text-xs text-fg-subtle transition-opacity duration-150", active ? "opacity-100" : "opacity-0")}>
      {active ? "Updating…" : ""}
    </span>
  );
}

/** A titled panel: the unit the overview and detail pages are built from. */
export function Panel({
  title,
  action,
  children,
  className,
  flush = false,
}: {
  title: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
  /** Content runs to the panel's edges (tables). */
  flush?: boolean;
}) {
  return (
    <section className={cn("flex min-w-0 flex-col rounded-lg border border-line-subtle bg-surface", className)}>
      <header className="flex h-10 shrink-0 items-center justify-between gap-3 border-b border-line-subtle px-4">
        <h2 className="truncate text-13 font-medium">{title}</h2>
        {action && <div className="flex shrink-0 items-center gap-2 text-fg-muted">{action}</div>}
      </header>
      <div className={cn("min-w-0 flex-1", !flush && "p-4")}>{children}</div>
    </section>
  );
}

/** One number with its label. `value` is already formatted; unknown is a dash, never 0. */
export function StatTile({
  label,
  value,
  detail,
  tone,
  className,
}: {
  label: string;
  value: ReactNode;
  detail?: ReactNode;
  /** Colours the number when it means something (failures, open anomalies). Omit for neutral. */
  tone?: Tone;
  className?: string;
}) {
  return (
    <div className={cn("flex min-w-0 flex-col gap-1 rounded-lg border border-line-subtle bg-surface px-4 py-3", className)}>
      <span className="truncate text-xs text-fg-muted">{label}</span>
      <span className={cn("num truncate font-mono text-xl font-medium tracking-tight", tone && TONE_TEXT[tone])}>{value}</span>
      {detail && <span className="truncate text-xs text-fg-subtle">{detail}</span>}
    </div>
  );
}

export function StatTileSkeleton() {
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-line-subtle bg-surface px-4 py-3">
      <Skeleton className="h-3 w-20" />
      <Skeleton className="h-6 w-16" />
      <Skeleton className="h-3 w-24" />
    </div>
  );
}

/**
 * What a page with an id in its path shows until its body is ready (the `<Suspense>` fallback): a title,
 * a line and a few blocks. Hook-free and prop-light, so it can be part of the page's first HTML. Without
 * it, a page waiting on a slow script showed an empty main area, which looked like a page with nothing on it.
 */
export function PageSkeleton({ label }: { label: string }) {
  return (
    <div className="flex flex-col gap-4 px-6 pb-6 pt-5" role="group" aria-busy="true" aria-label={label}>
      <Skeleton className="h-6 w-56" />
      <Skeleton className="h-4 w-80" />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {Array.from({ length: 4 }, (_, index) => (
          <StatTileSkeleton key={index} />
        ))}
      </div>
      <Skeleton className="h-40 w-full rounded-lg" />
      <Skeleton className="h-28 w-full rounded-lg" />
    </div>
  );
}
