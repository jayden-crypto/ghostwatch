import { readFileSync } from "node:fs";

import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ConnectView } from "@/components/connect/connect-view";

const README = readFileSync("../README.md", "utf8");
/** What the page and README have in common: every line of code, however far it is indented there. */
const lines = (code: string) => code.split("\n").map((line) => line.trim()).filter(Boolean);

describe("Connect an agent", () => {
  it("shows README's own code", () => {
    render(<ConnectView />);
    const code = [screen.getByRole("region", { name: "Install command" }), screen.getByRole("region", { name: "Example agent" })];
    const known = new Set(lines(README));
    // The list of items is README's too, only written there inside a loop.
    const unknown = code.flatMap((block) => lines(block.textContent!)).filter((line) => !known.has(line) && line !== 'items = ["chair", "lamp"]');
    expect(unknown).toEqual([]);
  });

  it("shows no code for what isn't built", () => {
    render(<ConnectView />);
    const planned = within(screen.getByRole("region", { name: "Not implemented" }));
    expect(planned.getAllByRole("listitem")).toHaveLength(4);
    expect(planned.queryByRole("button")).toBeNull();
    expect(planned.getByText(/None of these works today/)).toBeInTheDocument();
  });
});
