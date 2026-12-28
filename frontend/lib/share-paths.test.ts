// @vitest-environment node
import { describe, expect, it } from "vitest";

import { isServedWhenShareOnly } from "./share-paths";

describe("what the share-only server serves", () => {
  it("serves the share page, its assets and the forwarder", () => {
    for (const target of ["/live", "/live?x=1", "/favicon.ico", "/_next/static/chunks/app.js", "/api/v1/share/stream", "/api/v1/share/events?after_seq=3"]) {
      expect(isServedWhenShareOnly(target), target).toBe(true);
    }
  });

  it("refuses everything else, including every other spelling of an allowed prefix", () => {
    for (const target of [
      "/",
      "/executions",
      "/live/",
      "/live/x",
      "/livex",
      "/api/v1/executions",
      "/api/v1/share",
      "/_next/image?url=%2Ffavicon.ico",
      "/_next/data/build/executions.json",
      // Raw request lines, as a client that does not normalise sends them.
      "/_next/static/../../executions",
      "/_next/static/./../executions",
      "/_next/static/%2e%2e/%2e%2e/executions",
      "/_next/static/%2E%2E/executions",
      "/_next/static/..%2F..%2Fexecutions",
      "/api/v1/share/..%2fexecutions",
      "/api/v1/share/%5c..%5cexecutions",
      "/_next/static\\..\\executions",
      "//_next/static/x",
      "/_next/static//x",
      "/%6Cive",
      // Not valid percent-encoding: Next would answer it with a 500 and a stack trace in the log.
      "/api/v1/share/%",
      "/_next/static/%ff",
    ]) {
      expect(isServedWhenShareOnly(target), target).toBe(false);
    }
  });
});
