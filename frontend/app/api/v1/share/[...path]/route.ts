/**
 * `/api/v1/share/*` → the share gateway (contract §13). The page and its share API are one origin, so
 * the participant cookie works with a plain EventSource and nothing needs CORS. Only the share-only
 * server (`npm run start:share`) forwards; the dashboard answers 404 here, so it never reaches the gateway.
 */
import { forwardShareRequest } from "@/lib/share-forwarder";
import { forwardedProto, isShareOnly, shareGatewayUrl } from "@/lib/share-only";

async function forward(request: Request, ctx: RouteContext<"/api/v1/share/[...path]">): Promise<Response> {
  if (!isShareOnly()) return new Response("Not found", { status: 404, headers: { "Cache-Control": "no-store" } });
  const { path } = await ctx.params;
  return forwardShareRequest(request, path, { gateway: shareGatewayUrl(), proto: forwardedProto() });
}

export const GET = forward;
export const POST = forward;
