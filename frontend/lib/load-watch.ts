/**
 * Notices a page that can't finish loading, so the dashboard can say so instead of showing its loading
 * state for ever. Seen on 2026-12-26 by blocking requests in a production build:
 *
 * - One of the page's own scripts fails: the page stays on its loading state. React sees no error; the only
 *   sign is an `error` event on the `<script>` element, which doesn't bubble, so it is caught in the
 *   capture phase.
 * - The page's `?_rsc=` request fails (on first load, or on a click after Next falls back to a full load):
 *   the same, plus an unhandled `TypeError` from `fetch`.
 * - A prefetched script for another link fails the same way, on a page that loaded fine (seen by Jayden on
 *   2026-12-26), so the mark alone says nothing about this page.
 *
 * Only an observed failure counts, never a timer: a slow script is not a failed one. When one is seen, the
 * root element gets `data-load-failed`. The notice (`LoadFailedNotice`) shows only while that mark is set
 * and `<main>` holds nothing but a page's loading state (`data-page-loading`; see app/globals.css). Nothing reloads by
 * itself, so the cause stays visible. `/live` has its own page and is left alone.
 *
 * It runs as an inline script in the root layout's `<head>`, before Next's own scripts can fail.
 */
export const LOAD_WATCH_SCRIPT = `(function () {
  if (location.pathname === "/live" || location.pathname.indexOf("/live/") === 0) return;
  var failed = function () { document.documentElement.setAttribute("data-load-failed", ""); };
  window.addEventListener("error", function (event) {
    var target = event.target;
    var url = target && (target.src || target.href);
    if (target && target !== window && typeof url === "string" && url.indexOf("/_next/") !== -1) failed();
  }, true);
  window.addEventListener("unhandledrejection", function (event) {
    if (event.reason instanceof TypeError) failed();
  });
})();`;
