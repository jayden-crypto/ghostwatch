import { Suspense, type ReactNode } from "react";

import { Breadcrumbs } from "./breadcrumbs";
import { CommandPalette } from "./command-palette";
import { KeepPlace } from "./keep-place";
import { LoadFailedNotice } from "./load-failed-notice";
import { ModeBadge } from "./mode-badge";
import { Sidebar, SidebarFallback } from "./sidebar";

export function AppShell({ children }: { children: ReactNode }) {
  return (
    // One row capped at the viewport height, so <main> scrolls instead of the row growing with it.
    <div className="grid h-full grid-cols-[minmax(0,1fr)] grid-rows-[auto_minmax(0,1fr)] sm:grid-cols-[200px_minmax(0,1fr)] sm:grid-rows-[minmax(0,1fr)]">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded-md focus:bg-raised focus:px-3 focus:py-1.5"
      >
        Skip to content
      </a>
      {/* The sidebar and breadcrumbs read the URL, which is only known per request. */}
      <Suspense fallback={<SidebarFallback />}>
        <Sidebar />
      </Suspense>
      <div className="mx-1 mb-1 flex sm:mx-0 sm:my-2 sm:mr-2 min-h-0 min-w-0 flex-col overflow-hidden rounded-[14px] border border-line-subtle bg-background">
        <header className="flex h-14 shrink-0 items-center gap-3 border-b border-line-subtle px-4 max-sm:h-11 sm:px-5">
          <Suspense fallback={<span className="flex-1" />}>
            <Breadcrumbs />
          </Suspense>
          <ModeBadge />
          <CommandPalette />
        </header>
        <LoadFailedNotice />
        <main id="main" tabIndex={-1} className="min-h-0 flex-1 overflow-y-auto outline-none">
          {children}
        </main>
        <KeepPlace />
      </div>
    </div>
  );
}
