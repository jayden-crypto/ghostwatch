import type { Metadata } from "next";

import { LiveModeBadge } from "@/components/live/live-mode-badge";

export const metadata: Metadata = {
  title: "Live run",
  robots: { index: false, follow: false },
};

/**
 * The share page's own frame. No sidebar and no dashboard links: people here see one run and
 * nothing else. Served by the share-only server too, so it must not import dashboard code.
 */
export default function LiveLayout({ children }: LayoutProps<"/live">) {
  return (
    <div className="h-full overflow-y-auto">
      <header className="flex h-12 items-center gap-3 border-b border-line px-4">
        <span className="text-sm font-semibold tracking-tight">Ghostwatch</span>
        <span className="text-xs text-fg-subtle">Live run</span>
        <span className="ml-auto">
          <LiveModeBadge />
        </span>
      </header>
      <main id="main" className="mx-auto w-full max-w-5xl px-4 py-6">
        {children}
      </main>
    </div>
  );
}
