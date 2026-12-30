/**
 * What a key does in the step tree of `/live`, while the tree has the focus. The trace page has its own keys, which
 * work anywhere on that page (components/trace/trace-view).
 */
import type { ID } from "@/lib/api/types";
import type { TraceRow } from "@/lib/trace/tree";

export type TreeAction = { do: "move" | "inspect" | "toggle"; stepId: ID } | { do: "close" };

/** Null when the key means nothing here, so that it keeps what it normally does. */
export function treeAction(key: string, rows: readonly TraceRow[], cursorId: ID | null): TreeAction | null {
  const index = rows.findIndex((row) => row.step.id === cursorId);
  const move = (to: number): TreeAction | null => {
    const row = rows[Math.min(rows.length - 1, Math.max(0, to))];
    return row ? { do: "move", stepId: row.step.id } : null;
  };
  const row = rows[index];
  switch (key) {
    case "ArrowDown":
      return move(index + 1);
    case "ArrowUp":
      return move(index - 1);
    case "Home":
      return move(0);
    case "End":
      return move(rows.length - 1);
    case "Enter":
    case " ":
      return row ? { do: "inspect", stepId: row.step.id } : move(0);
    case "ArrowRight":
    case "ArrowLeft":
      return row?.hasChildren && row.collapsed === (key === "ArrowRight") ? { do: "toggle", stepId: row.step.id } : null;
    case "Escape":
      return { do: "close" };
    default:
      return null;
  }
}
