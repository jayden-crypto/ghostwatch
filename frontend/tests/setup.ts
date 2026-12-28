import "@testing-library/jest-dom/vitest";

import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// jsdom does not lay anything out, so it has no scrolling. (Server-side tests run without a DOM.)
if (typeof Element !== "undefined") Element.prototype.scrollIntoView ??= () => undefined;
// Nor sizes: Radix's checkbox observes its own, and nothing ever resizes here.
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

// How long findBy… and waitFor look for something. A busy computer needs more than the default of 1 s.
configure({ asyncUtilTimeout: 5_000 });

afterEach(cleanup);
