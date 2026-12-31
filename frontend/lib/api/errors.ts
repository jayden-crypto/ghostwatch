import { ERROR_CODES, type ErrorCode, type ErrorEnvelope, type Json } from "./types";

/**
 * Every failed request, whichever adapter made it.
 *
 * `code` is a contract error code when the backend answered with the error envelope (§0), or one
 * of two client-side codes when it did not: `network_error` (no answer at all) and
 * `invalid_response` (an answer that is not the contract's shape).
 */
export class ApiError extends Error {
  readonly code: ErrorCode | "network_error" | "invalid_response";
  /** HTTP status, or null when no response arrived. */
  readonly status: number | null;
  readonly details: Json;

  constructor(code: ApiError["code"], message: string, status: number | null = null, details: Json = null) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

export const isApiError = (error: unknown): error is ApiError => error instanceof ApiError;

export const isNotFound = (error: unknown): boolean => isApiError(error) && error.code === "not_found";

const isErrorCode = (value: unknown): value is ErrorCode =>
  typeof value === "string" && (ERROR_CODES as readonly string[]).includes(value);

/** The contract's error envelope, if `body` is one. */
export function parseErrorEnvelope(body: unknown): ErrorEnvelope["error"] | null {
  if (typeof body !== "object" || body === null) return null;
  const error = (body as { error?: unknown }).error;
  if (typeof error !== "object" || error === null) return null;
  const { code, message, details } = error as { code?: unknown; message?: unknown; details?: unknown };
  if (!isErrorCode(code) || typeof message !== "string") return null;
  return { code, message, details: (details ?? null) as Json };
}

export const HTTP_STATUS: Record<ErrorCode, number> = {
  bad_request: 400,
  unauthorized: 401,
  not_found: 404,
  conflict: 409,
  execution_already_terminal: 409,
  validation_error: 422,
  side_effect_authorization_required: 422,
  internal_error: 500,
  llm_unavailable: 503,
  forbidden: 403,
  run_not_controllable: 409,
  invalid_control_transition: 409,
  not_in_control: 409,
  rate_limited: 429,
  database_unavailable: 503,
};

/** What a 422 says is wrong with one field of the request body, or null if it doesn't name that field. */
export function fieldProblem(error: unknown, field: string): string | null {
  if (!isApiError(error) || error.code !== "validation_error" || !Array.isArray(error.details)) return null;
  for (const detail of error.details) {
    if (typeof detail !== "object" || detail === null || Array.isArray(detail)) continue;
    const { loc, msg } = detail;
    if (Array.isArray(loc) && loc.includes(field) && typeof msg === "string") return msg;
  }
  return null;
}

/** What to show a person for any thrown value. */
export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return "Something went wrong.";
}
