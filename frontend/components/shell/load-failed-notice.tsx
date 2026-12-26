import { CircleAlert } from "lucide-react";

/**
 * Shown only once `LOAD_WATCH_SCRIPT` (lib/load-watch.ts) has seen a script or the page's data fail to load:
 * hidden by CSS until the root element has `data-load-failed`, and then only while `<main>` shows nothing but
 * a loading state (app/globals.css). No JavaScript of its own, because the page's
 * JavaScript is what failed. The link reloads the address the window is on.
 */
export function LoadFailedNotice() {
  return (
    <div
      data-load-notice=""
      role="alert"
      className="items-center gap-2 border-b border-line-subtle bg-surface px-5 py-2 text-sm text-fg-muted"
    >
      <CircleAlert className="size-4 text-failed" strokeWidth={1.5} aria-hidden="true" />
      <span>This page didn&apos;t load.</span>
      <a href="" className="font-medium text-fg underline underline-offset-2">
        Reload
      </a>
    </div>
  );
}
