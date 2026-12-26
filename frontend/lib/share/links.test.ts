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
    const exists = createRefusalOf(new ApiError("controller_link_exists", "Revoke it first.", 409, { link_id: "shr_1" }));
    expect(exists).toEqual({ title: "This run already has a controller link", detail: "Revoke it first.", code: "controller_link_exists · HTTP 409", linkId: "shr_1" });
    expect(createRefusalOf(new ApiError("run_not_controllable", "No.", 409)).title).toMatch(/only have viewer links/);
    expect(createRefusalOf(new ApiError("execution_already_terminal", "Ended.", 409)).title).toMatch(/has ended/);
    expect(createRefusalOf(new ApiError("internal_error", "Boom.", 500))).toMatchObject({ title: "The link could not be created", code: "internal_error · HTTP 500" });
  });

  it("ignores a link_id that isn't a string", () => {
    expect(createRefusalOf(new ApiError("controller_link_exists", "x", 409, ["shr_1"])).linkId).toBeNull();
    expect(createRefusalOf(new ApiError("controller_link_exists", "x", 409, { link_id: 7 })).linkId).toBeNull();
  });
});
