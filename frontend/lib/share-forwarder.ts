/**
 * The forwarder from `/api/v1/share/*` on this origin to the share gateway (contract §13).
 *
 * It passes on only the §13 endpoints, with only the headers they need, and sets X-Forwarded-Proto
 * itself. Streams go through unbuffered and uncompressed, and the request to the gateway is closed as
 * soon as the browser goes away. Kept apart from the route handler so it can be tested without Next.
 */

/** §13's endpoints (v1.4) and their methods. Anything else is answered here and never reaches the gateway. */
const ENDPOINTS: Readonly<Record<string, readonly string[]>> = {
  join: ["POST"],
  session: ["GET"],
  trace: ["GET"],
  events: ["GET"],
  control: ["GET"],
  "control/request": ["POST"],
  "control/hand-off": ["POST"],
  "control/release": ["POST"],
  "control/changes": ["GET"],
  heartbeat: ["POST"],
  interventions: ["GET", "POST"],
  hint: ["GET"],
  stream: ["GET"],
};

/** Request headers the gateway reads. Nothing else is passed on: no Host, no X-Forwarded-* of the caller's. */
const REQUEST_HEADERS = ["authorization", "cookie", "content-type", "accept"] as const;
/** Response headers passed back, besides Set-Cookie. */
const RESPONSE_HEADERS = ["content-type", "cache-control", "x-accel-buffering", "retry-after"] as const;

/** §13: POST bodies are at most 64 KB. Checked here too, so a huge body is never held in memory. */
export const MAX_BODY_BYTES = 64 * 1024;

export interface ForwardOptions {
  gateway: string;
  proto: "https" | "http";
  fetcher?: typeof fetch;
}

function plain(status: number, text: string, headers: Record<string, string> = {}): Response {
  return new Response(text, { status, headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store", ...headers } });
}

/** The contract's own answer to an oversized body (§13: 400 bad_request), in its error envelope. */
function tooLarge(): Response {
  const error = { code: "bad_request", message: `Request bodies are limited to ${MAX_BODY_BYTES / 1024} KB.`, details: null };
  return Response.json({ error }, { status: 400, headers: { "Cache-Control": "no-store" } });
}

/** The body, or null if it is longer than MAX_BODY_BYTES. Read in chunks, so the limit holds without a Content-Length. */
async function readBody(request: Request): Promise<Uint8Array | null> {
  const declared = Number(request.headers.get("content-length"));
  if (Number.isFinite(declared) && declared > MAX_BODY_BYTES) return null;
  if (!request.body) return new Uint8Array();
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BODY_BYTES) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

export async function forwardShareRequest(request: Request, path: readonly string[], options: ForwardOptions): Promise<Response> {
  // Next has already split the path at "/". A segment that still holds one came from an encoded slash.
  const plainSegments = path.length > 0 && path.every((segment) => segment !== "" && !segment.includes("/"));
  const endpoint = plainSegments ? path.join("/") : undefined;
  const methods = endpoint !== undefined && Object.hasOwn(ENDPOINTS, endpoint) ? ENDPOINTS[endpoint] : undefined;
  if (!endpoint || !methods) return plain(404, "Not found");
  if (!methods.includes(request.method)) return plain(405, "Method not allowed", { Allow: methods.join(", ") });

  const headers = new Headers();
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  headers.set("X-Forwarded-Proto", options.proto);
  // Node's fetch would decompress a gzipped answer and keep its Content-Encoding: ask for none.
  headers.set("Accept-Encoding", "identity");

  let body: Uint8Array | undefined;
  if (request.method === "POST") {
    const read = await readBody(request);
    if (read === null) return tooLarge();
    body = read;
  }

  // Aborted when the browser leaves, whether Next reports that on the request or by cancelling the body.
  const upstreamRequest = new AbortController();
  const abort = () => upstreamRequest.abort();
  if (request.signal.aborted) abort();
  request.signal.addEventListener("abort", abort, { once: true });

  const url = new URL(`/api/v1/share/${endpoint}`, `${options.gateway}/`);
  url.search = new URL(request.url).search;

  let upstream: Response;
  try {
    upstream = await (options.fetcher ?? fetch)(url, {
      method: request.method,
      headers,
      body: body as BodyInit | undefined,
      redirect: "manual",
      cache: "no-store",
      signal: upstreamRequest.signal,
    });
  } catch {
    request.signal.removeEventListener("abort", abort);
    return plain(502, "The share gateway did not answer.");
  }

  const responseHeaders = new Headers();
  for (const name of RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value !== null) responseHeaders.set(name, value);
  }
  for (const cookie of upstream.headers.getSetCookie()) responseHeaders.append("Set-Cookie", cookie);

  const isStream = (upstream.headers.get("content-type") ?? "").startsWith("text/event-stream");
  if (isStream) {
    // no-transform keeps Next's gzip off the stream; compressing it would hold frames back.
    responseHeaders.set("Cache-Control", "no-cache, no-transform");
    responseHeaders.set("X-Accel-Buffering", "no");
  }

  if (!upstream.body) {
    request.signal.removeEventListener("abort", abort);
    return new Response(null, { status: upstream.status, headers: responseHeaders });
  }
  const reader = upstream.body.getReader();
  const passThrough = new ReadableStream<Uint8Array>({
    async pull(controller) {
      try {
        const { done, value } = await reader.read();
        if (done) {
          request.signal.removeEventListener("abort", abort);
          controller.close();
        } else {
          controller.enqueue(value);
        }
      } catch (error) {
        controller.error(error);
      }
    },
    cancel() {
      abort();
      return reader.cancel().catch(() => undefined);
    },
  });
  return new Response(passThrough, { status: upstream.status, headers: responseHeaders });
}
