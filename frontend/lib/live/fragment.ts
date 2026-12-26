/**
 * The share link's token travels in the URL fragment (`/live#t=<token>`), which the browser never
 * sends to any server. These helpers read it and drop it, so it never reaches a query string,
 * a query key, a log line or an error message.
 */

/** The token in a `location.hash` such as `#t=gws_…`, or null when there is none. */
export function readShareToken(hash: string): string | null {
  const params = new URLSearchParams(hash.startsWith("#") ? hash.slice(1) : hash);
  const token = params.get("t")?.trim();
  return token ? token : null;
}

/** The same address without its fragment: what the address bar shows once the token has been used. */
export function withoutFragment(location: Pick<Location, "pathname" | "search">): string {
  return `${location.pathname}${location.search}`;
}
