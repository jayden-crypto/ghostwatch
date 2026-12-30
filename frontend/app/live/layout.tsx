import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Live run",
  robots: { index: false, follow: false },
};

/**
 * The share page's own frame, with its own shades (`live-shell` in globals.css). No dashboard navigation or
 * links: people here see one run and nothing else. Served by the share-only server too, so it must not import
 * dashboard code.
 */
export default function LiveLayout({ children }: LayoutProps<"/live">) {
  return (
    <main id="main" className="live-shell h-full overflow-y-auto">
      {children}
    </main>
  );
}
