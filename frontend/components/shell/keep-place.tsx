"use client";

import { useEffect } from "react";

const here = () => `${window.location.pathname}${window.location.search}`;
/** How long a page that comes back may take to be as long as it was. */
const SETTLE_MS = 3_000;
const places = new Map<string, number>();
const READER_MOVES = ["wheel", "touchstart", "pointerdown", "keydown"] as const;

/** A filter, tab or step changes the address without a scroll: the place goes along to the new one. */
export function carryPlace() {
  const main = document.getElementById("main");
  if (main) places.set(here(), main.scrollTop);
}

/**
 * Back and Forward return to the place the reader left, in <main>. A browser does that for the page itself
 * only, and here <main> scrolls. The places are kept per address until the tab is reloaded.
 */
export function KeepPlace() {
  useEffect(() => {
    const main = document.getElementById("main");
    if (!main) return;
    let stop: (() => void) | null = null;

    const onScroll = () => {
      // While a place is being restored, the page that is leaving scrolls too.
      if (!stop) places.set(here(), main.scrollTop);
    };
    const onPopState = () => {
      stop?.();
      const url = here();
      const place = places.get(url) ?? 0;
      const restore = () => {
        if (here() !== url) stop?.();
        else main.scrollTop = place;
      };
      // The page may come back in parts: go there after each one, until it stands or the reader moves.
      const observer = new MutationObserver(restore);
      observer.observe(main, { subtree: true, childList: true, attributes: true, attributeFilter: ["style", "hidden"] });
      const timer = setTimeout(() => stop?.(), SETTLE_MS);
      const cancel = () => stop?.();
      for (const type of READER_MOVES) window.addEventListener(type, cancel, { capture: true, passive: true });
      stop = () => {
        stop = null;
        observer.disconnect();
        clearTimeout(timer);
        for (const type of READER_MOVES) window.removeEventListener(type, cancel, { capture: true });
      };
      restore();
    };

    main.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("popstate", onPopState);
    return () => {
      stop?.();
      main.removeEventListener("scroll", onScroll);
      window.removeEventListener("popstate", onPopState);
    };
  }, []);
  return null;
}
