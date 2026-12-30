import { describe, expect, it } from "vitest";

import { buildTree, visibleRows } from "@/lib/trace/tree";
import { fixtures } from "@/mocks/fixtures";

import { treeAction } from "./tree-keys";

const [template] = fixtures["share.trace"].steps;
const step = (id: string, ordinal: number, parent: string | null = null) => ({ ...template, id, ordinal, parent_step_id: parent });
const tree = buildTree([step("a", 1), step("a1", 2, "a"), step("b", 3)]);
const open = visibleRows(tree, new Set());
const closed = visibleRows(tree, new Set(["a"]));

describe("treeAction", () => {
  it("moves through the rows and stops at both ends", () => {
    expect(treeAction("ArrowDown", open, null)).toEqual({ do: "move", stepId: "a" });
    expect(treeAction("ArrowDown", open, "a")).toEqual({ do: "move", stepId: "a1" });
    expect(treeAction("ArrowDown", open, "b")).toEqual({ do: "move", stepId: "b" });
    expect(treeAction("ArrowUp", open, "b")).toEqual({ do: "move", stepId: "a1" });
    expect(treeAction("ArrowUp", open, "a")).toEqual({ do: "move", stepId: "a" });
    expect(treeAction("End", open, "a")).toEqual({ do: "move", stepId: "b" });
    expect(treeAction("Home", open, "b")).toEqual({ do: "move", stepId: "a" });
  });

  it("opens the row with Enter or Space, and goes to the first one when there is no cursor", () => {
    expect(treeAction("Enter", open, "a1")).toEqual({ do: "inspect", stepId: "a1" });
    expect(treeAction(" ", open, "a1")).toEqual({ do: "inspect", stepId: "a1" });
    expect(treeAction("Enter", open, null)).toEqual({ do: "move", stepId: "a" });
  });

  it("folds with Left and unfolds with Right, only where there is something to fold", () => {
    expect(treeAction("ArrowLeft", open, "a")).toEqual({ do: "toggle", stepId: "a" });
    expect(treeAction("ArrowRight", open, "a")).toBeNull();
    expect(treeAction("ArrowRight", closed, "a")).toEqual({ do: "toggle", stepId: "a" });
    expect(treeAction("ArrowLeft", open, "b")).toBeNull();
  });

  it("leaves every other key alone, and has nothing to move to without rows", () => {
    expect(treeAction("Tab", open, "a")).toBeNull();
    expect(treeAction("ArrowDown", [], null)).toBeNull();
  });
});
