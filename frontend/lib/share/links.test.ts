import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api/errors";

import { createRefusalOf, linkStateOf } from "./links";

describe("linkStateOf", () => {
  const now = Date.parse("2026-12-26T12:00:00Z");
  it("tells active, expired and revoked apart", () => {
    expect(linkStateOf({ expires_at: "2026-12-26T13:00:00Z", revoked_at: null }, now)).toBe("active");
    expect(linkStateOf({ expires_at: "2026-12-26T12:00:00Z", revoked_at: null }, now)).toBe("expired");
    expect(linkStateOf({ expires_at: "2026-12-26T13:00:00Z", revoked_at: "2026-12-26T11:00:00Z" }, now)).toBe("revoked");
    expect(linkStateOf({ expires_at: "2026-12-26T10:00:00Z", revoked_at: "2026-12-26T09:00:00Z" }, now)).toBe("revoked");
  });
});

describe("createRefusalOf", () => {
  it("names each refusal and keeps the server's message", () => {
    expect(createRefusalOf(new ApiError("run_not_controllable", "No.", 409))).toEqual({
      title: "This run can't be controlled, so it can only have viewer links",
      detail: "No.",
      code: "run_not_controllable · HTTP 409",
    });
    expect(createRefusalOf(new ApiError("execution_already_terminal", "Ended.", 409)).title).toMatch(/has ended/);
    expect(createRefusalOf(new ApiError("internal_error", "Boom.", 500))).toMatchObject({ title: "The link could not be created", code: "internal_error · HTTP 500" });
  });
});
