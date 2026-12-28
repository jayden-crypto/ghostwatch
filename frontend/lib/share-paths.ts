/**
 * What the share-only server (`scripts/start-share.mjs`) serves, and how it tells the forwarder that it
 * is the share-only server. No imports and no side effects: Node loads this file straight from the
 * script (type stripping), and the unit tests load it without starting anything.
 */

/** Exact paths, then prefixes, that the share-only server serves. */
const SHARE_PATHS = new Set(["/live", "/favicon.ico"]);
const SHARE_PREFIXES = ["/_next/static/", "/api/v1/share/"];

/**
 * Whether a raw request target (path and query, as the HTTP request line has it) is served. Anything
 * encoded or relative (`%2e`, `%2f`, `%5c`, `..`, `.`, a backslash) is refused, so no other spelling
 * of a dashboard path can pass the list. So is anything that isn't valid percent-encoding.
 */
export function isServedWhenShareOnly(target: string): boolean {
  const pathname = target.split("?")[0];
  if (/%2e|%2f|%5c|\\|\/\.\.?(\/|$)|\/\//i.test(pathname)) return false;
  try {
    decodeURIComponent(pathname);
  } catch {
    return false;
  }
  return SHARE_PATHS.has(pathname) || SHARE_PREFIXES.some((prefix) => pathname.startsWith(prefix));
}

/**
 * Set on `globalThis` by the share-only server, in its own process, before Next starts. Not an
 * environment variable, so `next start` with any environment can't turn the forwarder on.
 */
export const SHARE_ONLY_MARKER = Symbol.for("ghostwatch.share-only-server");
