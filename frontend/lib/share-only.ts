/**
 * Server-side settings for sharing a run (plan §2, contract §13). Read from the environment on every
 * call, at request time: the dashboard and the share-only server are one production build started
 * twice, so none of this may be fixed when the app is built. Never imported by browser code.
 */

/** True in the share-only server (`npm run start:share`, which sets SHARE_ONLY=1 in its own process). */
export function isShareOnly(): boolean {
  return process.env.SHARE_ONLY === "1";
}

/** The share gateway's fixed address. It never comes from a request. */
export function shareGatewayUrl(): string {
  return (process.env.SHARE_GATEWAY_URL || "http://127.0.0.1:8002").replace(/\/+$/, "");
}

/**
 * What the forwarder tells the gateway about the page's scheme: that of SHARE_PUBLIC_ORIGIN, or http
 * when none is set. Behind a tunnel the request itself always arrives over plain HTTP.
 */
export function forwardedProto(): "https" | "http" {
  const origin = process.env.SHARE_PUBLIC_ORIGIN ?? "";
  return /^https:\/\//i.test(origin.trim()) ? "https" : "http";
}
