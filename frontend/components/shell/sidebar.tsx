"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { BrandMark } from "@/components/brand";
import { isActive, LIVE_ITEMS, NAV_ITEMS } from "@/lib/nav";
import { cn } from "@/lib/utils";

function Wordmark() {
  return (
    <Link href="/" className="flex h-11 shrink-0 items-center gap-2.5 px-4 text-sm font-semibold tracking-tight max-sm:pr-2 sm:h-14">
      <BrandMark className="size-5" />
      <span className="max-sm:sr-only">Ghostwatch</span>
    </Link>
  );
}

function Frame({ pathname }: { pathname: string | null }) {
  return (
    // On a phone, a row above the page that scrolls sideways: beside the page it took half the width.
    <aside className="flex min-h-0 min-w-0 max-sm:overflow-x-auto sm:flex-col">
      <Wordmark />
      <nav aria-label="Main" className="flex gap-px px-2 max-sm:items-center max-sm:pl-0 sm:flex-col sm:py-2">
        {NAV_ITEMS.map(({ href, label, icon: Icon }, index) => {
          const active = pathname !== null && isActive(href, pathname);
          return (
            <Link
              key={href}
              href={href}
              aria-current={active ? "page" : undefined}
              className={cn(
                "flex h-8 items-center gap-2.5 rounded-md px-2 whitespace-nowrap text-fg-muted max-sm:gap-1.5 transition-colors duration-150 ease-out hover:bg-raised hover:text-fg",
                active && "bg-raised font-medium text-fg",
                // A gap after the live pages.
                index === LIVE_ITEMS.length - 1 && "max-sm:mr-2 sm:mb-4",
              )}
            >
              <Icon className="size-4 shrink-0" strokeWidth={1.75} aria-hidden="true" />
              {label}
            </Link>
          );
        })}
      </nav>
    </aside>
  );
}

export function Sidebar() {
  return <Frame pathname={usePathname()} />;
}

/** The same layout with nothing highlighted, shown until the URL is known. */
export function SidebarFallback() {
  return <Frame pathname={null} />;
}
