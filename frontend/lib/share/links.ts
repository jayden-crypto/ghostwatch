/**
 * Share links on the dashboard (contract §14, plan A1): what state a link is in, and what to say when
 * the API refuses to create one. The server decides every rule; this only names its answers.
 */
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ShareLink, ShareRole } from "@/lib/api/types";

/** How many links the dialog asks for at once. */
export const SHARE_LINK_PAGE = 200;

export type LinkState = "active" | "expired" | "revoked";

/** Revoked wins over expired: a link revoked before it ran out says so. */
export function linkStateOf(link: Pick<ShareLink, "expires_at" | "revoked_at">, now: number): LinkState {
  if (link.revoked_at !== null) return "revoked";
  return Date.parse(link.expires_at) <= now ? "expired" : "active";
}

export const ROLE_LABEL: Record<ShareRole, string> = { viewer: "Viewer", controller: "Controller" };

export interface CreateRefusal {
  title: string;
  detail: string;
  /** The code and HTTP status, when the API answered. */
  code: string | null;
  /** For controller_link_exists: the link that is in the way. */
  linkId: string | null;
}

export function createRefusalOf(error: unknown): CreateRefusal {
  const code = isApiError(error) ? `${error.code} · HTTP ${error.status}` : null;
  const detail = errorMessage(error);
  if (!isApiError(error)) return { title: "The link could not be created", detail, code, linkId: null };
  switch (error.code) {
    case "controller_link_exists": {
      const details = error.details;
      const linkId =
        typeof details === "object" && details !== null && !Array.isArray(details) && typeof details.link_id === "string" ? details.link_id : null;
      return { title: "This run already has a controller link", detail, code, linkId };
    }
    case "run_not_controllable":
      return { title: "This run can't be controlled, so it can only have viewer links", detail, code, linkId: null };
    case "execution_already_terminal":
      return { title: "The run has ended, so it can't get a controller link", detail, code, linkId: null };
    default:
      return { title: "The link could not be created", detail, code, linkId: null };
  }
}
