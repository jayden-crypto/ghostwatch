import { describe, expect, it } from "vitest";

import { readShareToken, withoutFragment } from "./fragment";

describe("readShareToken", () => {
  it("reads t from the fragment", () => {
    expect(readShareToken("#t=gws_abc")).toBe("gws_abc");
    expect(readShareToken("t=gws_abc")).toBe("gws_abc");
    expect(readShareToken("#x=1&t=gws_abc")).toBe("gws_abc");
  });

  it("decodes it", () => {
    expect(readShareToken("#t=gws_a%2Db")).toBe("gws_a-b");
  });

  it("is null when there is no token", () => {
    for (const hash of ["", "#", "#t=", "#t=%20", "#token=gws_abc"]) expect(readShareToken(hash)).toBeNull();
  });
});

describe("withoutFragment", () => {
  it("keeps the path and query", () => {
    expect(withoutFragment({ pathname: "/live", search: "" })).toBe("/live");
    expect(withoutFragment({ pathname: "/live", search: "?__stream=fail" })).toBe("/live?__stream=fail");
  });
});
