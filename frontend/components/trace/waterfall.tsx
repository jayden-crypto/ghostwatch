"use client";

/**
 * The trace waterfall: one row per step, a tree on the left and a time axis on the right.
 *
 * A bar's position and width come from the step's `offset_ms` and `duration_ms` relative to the
 * span of the execution. Rows are virtualised, so a trace with hundreds of steps scrolls as
 * smoothly as one with five.
 */
import { useVirtualizer } from "@tanstack/react-virtual";
import { ChevronRight } from "lucide-react";
import { useEffect, useId, useMemo, useRef, type KeyboardEvent } from "react";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { ID } from "@/lib/api/types";
import { isBlockedByPause, metaOf, REPLAY_SOURCE, stepStatusMeta, STEP_TYPE, TONE_TEXT } from "@/lib/enums";
import { formatDuration } from "@/lib/format";
import { replaySourceOf, stepTitleOf } from "@/lib/json";
import { LATE_STEP_HINT, type LateStep } from "@/lib/trace/late";
import { axisTicks, barFor, tickLabel } from "@/lib/trace/layout";
import type { TraceRow } from "@/lib/trace/tree";
import { cn } from "@/lib/utils";

export const ROW_HEIGHT = 28;
/** The line of times above the steps. */
export const WATERFALL_HEADER = 32;
const INDENT = 14;
/** The tree column: wide enough for a nested name, never more than its share of a narrow pane. */
const COLUMNS = "grid grid-cols-[minmax(180px,36%)_minmax(0,1fr)]";

const BAR_TONE = {
  completed: "bg-fg-muted/55 group-hover/row:bg-fg-muted/80",
  failed: "bg-failed",
  running: "bar-live bg-running/70",
} as const;

interface WaterfallProps {
  rows: TraceRow[];
  /** The time the axis covers, in ms from the execution's start. */
  span: number;
  /** "Now" in ms from the execution's start; bars of running steps end here. Null once the run has ended. */
  nowOffset: number | null;
  selectedId: ID | null;
  /** The keyboard cursor: the row j/k last moved to. */
  cursorId: ID | null;
  /** Steps referenced by the active anomaly's evidence. */
  highlighted: ReadonlySet<ID>;
  /** Steps that reached Ghostwatch only after it had timed the run out. Passed in: /live uses this component too. */
  late?: ReadonlyMap<ID, LateStep>;
  onSelect: (stepId: ID) => void;
  onToggle: (stepId: ID) => void;
  /** Keys pressed while the tree has the focus. The trace page leaves it out: it listens on the whole page. */
  onKeyDown?: (event: KeyboardEvent) => void;
  /** Changes when a deep link should be scrolled to and flashed. */
  focusRequest: { stepId: ID; at: number } | null;
  /** Keep the newest step in view as steps arrive, unless the reader has scrolled up. */
  followEnd?: boolean;
}

export function Waterfall({ rows, span, nowOffset, selectedId, cursorId, highlighted, late, onSelect, onToggle, onKeyDown, focusRequest, followEnd = false }: WaterfallProps) {
  const scroller = useRef<HTMLDivElement>(null);
  const treeId = useId();
  // TanStack Virtual returns functions the React Compiler cannot memoize, so it leaves this component
  // uncompiled. That is the intended behaviour: the virtualizer does its own bookkeeping.
  // eslint-disable-next-line react-hooks/incompatible-library
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scroller.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 12,
  });
  const items = virtualizer.getVirtualItems();
  // Only rows on screen exist, so the cursor's may be missing for a moment while the list scrolls to it.
  const cursorShown = cursorId !== null && items.some((item) => rows[item.index]?.step.id === cursorId);
  const ticks = useMemo(() => axisTicks(span), [span]);
  const indexOf = useMemo(() => new Map(rows.map((row, index) => [row.step.id, index])), [rows]);

  // Keep the keyboard cursor on screen as it moves.
  useEffect(() => {
    const index = cursorId === null ? undefined : indexOf.get(cursorId);
    if (index !== undefined) virtualizer.scrollToIndex(index, { align: "auto" });
  }, [cursorId, indexOf, virtualizer]);

  // A deep link (?step=…) brings its step to the middle of the view.
  useEffect(() => {
    const index = focusRequest ? indexOf.get(focusRequest.stepId) : undefined;
    if (index !== undefined) virtualizer.scrollToIndex(index, { align: "center" });
    // Only a new request should scroll; row changes while polling must not yank the view back.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusRequest]);

  // Whether the reader is at the end. Measured when they scroll, because by the time a step has arrived the end has moved.
  const atEnd = useRef(true);
  useEffect(() => {
    const element = scroller.current;
    if (!followEnd || !element) return;
    const toEnd = () => {
      if (atEnd.current) element.scrollTop = element.scrollHeight;
    };
    toEnd();
    // The space for the list changes too: a pause or an instruction makes the box below it taller.
    const watch = new ResizeObserver(toEnd);
    watch.observe(element);
    return () => watch.disconnect();
  }, [followEnd, rows.length]);

  return (
    <div
      ref={scroller}
      className="h-full overflow-auto"
      data-testid="waterfall"
      onScroll={(event) => {
        const { scrollHeight, scrollTop, clientHeight } = event.currentTarget;
        atEnd.current = scrollHeight - scrollTop - clientHeight < ROW_HEIGHT;
      }}
    >
      <div className="min-w-[380px]">
        {/* Axis header */}
        <div className={cn(COLUMNS, "sticky top-0 z-20 h-8 border-b border-line-subtle bg-background text-xs text-fg-subtle")}>
          <div className="flex items-center border-r border-line-subtle pl-4">
            <span>Step</span>
          </div>
          <div className="relative mx-3" aria-hidden="true">
            {ticks.map((tick) => (
              <span
                key={tick}
                className="num absolute top-1/2 -translate-y-1/2 whitespace-nowrap font-mono text-[11px]"
                style={tick === 0 ? { left: 0 } : { left: `${(tick / span) * 100}%`, transform: "translateX(-50%)" }}
              >
                {tickLabel(tick, span)}
              </span>
            ))}
          </div>
        </div>

        {/* The tree keeps the focus and names the row with the cursor: a row that had it would lose it when it scrolls away. */}
        <div
          role="tree"
          aria-label="Execution steps"
          tabIndex={0}
          aria-activedescendant={cursorShown ? `${treeId}-${cursorId}` : undefined}
          onKeyDown={onKeyDown}
          className="relative focus-visible:-outline-offset-2"
          style={{ height: virtualizer.getTotalSize() }}
        >
          {/* Gridlines behind the bars, one per axis tick */}
          <div className={cn(COLUMNS, "pointer-events-none absolute inset-0")} aria-hidden="true">
            <div className="border-r border-line-subtle" />
            <div className="relative mx-3">
              {ticks.map((tick) => (
                <span key={tick} className="absolute inset-y-0 w-px bg-line-subtle" style={{ left: `${(tick / span) * 100}%` }} />
              ))}
            </div>
          </div>

          {items.map((item) => {
            const row = rows[item.index];
            const { step } = row;
            const title = stepTitleOf(step);
            const type = metaOf(STEP_TYPE, step.type, "StepType");
            const status = stepStatusMeta(step);
            const TypeIcon = type.icon;
            const StatusIcon = status.icon;
            // Only steps of a replay execution carry a replay source (contract §10).
            const replaySource = replaySourceOf(step);
            const source = replaySource && metaOf(REPLAY_SOURCE, replaySource, "ReplaySource");
            const SourceIcon = source?.icon;
            // In a run that has ended, nobody knows how long a step without an end took: its bar goes to the
            // end of the axis and it gets no duration.
            const bar = barFor(step, span, nowOffset ?? span);
            const unknownEnd = bar.open && nowOffset === null;
            const selected = step.id === selectedId;
            const lateStep = late?.get(step.id);
            const flash = focusRequest?.stepId === step.id;
            // The duration sits after the bar; before it when the bar ends near the right edge; and
            // inside it when the bar is so wide that neither side has room.
            const labelPlace = bar.left + bar.width <= 82 ? "after" : bar.left >= 16 ? "before" : "inside";
            return (
              <div
                key={step.id}
                id={`${treeId}-${step.id}`}
                role="treeitem"
                aria-level={row.depth + 1}
                aria-selected={selected}
                aria-expanded={row.hasChildren ? !row.collapsed : undefined}
                data-step-id={step.id}
                data-cursor={step.id === cursorId || undefined}
                data-highlighted={highlighted.has(step.id) || undefined}
                onClick={() => onSelect(step.id)}
                className={cn(
                  COLUMNS,
                  "group/row absolute inset-x-0 cursor-pointer text-13 transition-colors duration-150 ease-out hover:bg-raised/70",
                  selected && "bg-raised shadow-[inset_2px_0_0_var(--foreground)] hover:bg-raised",
                  !selected && "data-cursor:bg-raised/50 data-cursor:shadow-[inset_2px_0_0_var(--fg-subtle)]",
                  "data-highlighted:bg-timed-out/10",
                )}
                style={{ top: item.start, height: ROW_HEIGHT }}
              >
                {/* When a deep link lands here, a tint fades out over the row. */}
                {flash && <span key={focusRequest.at} aria-hidden="true" className="row-flash pointer-events-none absolute inset-0" />}

                <div className="flex min-w-0 items-center gap-1.5 border-r border-line-subtle pr-2" style={{ paddingLeft: 10 + row.depth * INDENT }}>
                  {row.hasChildren ? (
                    <button
                      type="button"
                      tabIndex={-1}
                      aria-label={`${row.collapsed ? "Expand" : "Collapse"} ${step.name}`}
                      onClick={(event) => {
                        event.stopPropagation();
                        onToggle(step.id);
                      }}
                      className="flex size-4 shrink-0 items-center justify-center rounded-sm text-fg-subtle hover:bg-hover hover:text-fg"
                    >
                      <ChevronRight className={cn("size-3 transition-transform duration-150 ease-out", !row.collapsed && "rotate-90")} aria-hidden="true" />
                    </button>
                  ) : (
                    <span className="size-4 shrink-0" />
                  )}
                  <span title={type.label} className="shrink-0">
                    <TypeIcon className="size-3.5 text-fg-subtle" aria-hidden="true" />
                    <span className="sr-only">{type.label}</span>
                  </span>
                  <span className={cn("truncate font-mono text-xs", step.status === "failed" && !isBlockedByPause(step) && "text-failed")}>{step.name}</span>
                  {title && <span className="min-w-0 truncate text-xs text-fg-subtle">{title}</span>}
                  {row.node.attempts > 1 && (
                    <span
                      title={`Attempt ${step.attempt} of ${row.node.attempts}`}
                      className="num shrink-0 rounded-sm border border-line px-1 font-mono text-[10px] leading-4 text-fg-muted"
                    >
                      {step.attempt}/{row.node.attempts}
                    </span>
                  )}
                  {lateStep && (
                    <span title={LATE_STEP_HINT[lateStep]} className="shrink-0 rounded-sm border border-timed-out/50 px-1 text-[10px] leading-4 text-timed-out">
                      late
                    </span>
                  )}
                  {row.collapsed && (
                    <span className="num shrink-0 font-mono text-[10px] text-fg-subtle" title={`${row.node.descendantCount} steps hidden`}>
                      +{row.node.descendantCount}
                    </span>
                  )}
                  {source && SourceIcon && (
                    <span title={`${source.label}: ${source.hint}`} className="ml-auto flex shrink-0 items-center gap-1 text-[10px] text-fg-subtle">
                      <SourceIcon className={cn("size-3", TONE_TEXT[source.tone])} aria-hidden="true" />
                      <span className={cn("hidden font-mono min-[1400px]:inline", TONE_TEXT[source.tone])}>{source.label.toLowerCase()}</span>
                      <span className="sr-only min-[1400px]:hidden">{source.label}</span>
                    </span>
                  )}
                  <span title={status.label} className={cn("shrink-0", !source && "ml-auto")}>
                    <StatusIcon
                      className={cn("size-3.5", TONE_TEXT[status.tone], status.spin && "animate-spin [animation-duration:1.4s]", step.status === "completed" && "opacity-60")}
                      aria-hidden="true"
                    />
                    <span className="sr-only">{status.label}</span>
                  </span>
                </div>

                <div className="relative mx-3">
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <div
                        className="absolute inset-y-0 flex items-center"
                        style={{ left: `${bar.left}%`, width: `max(2px, ${bar.width}%)` }}
                      >
                        <span data-bar className={cn("h-2.5 w-full rounded-[2px]", BAR_TONE[step.status] ?? BAR_TONE.completed)} />
                        <span
                          className={cn(
                            "num pointer-events-none absolute whitespace-nowrap font-mono text-[11px]",
                            labelPlace === "after" && "left-full ml-1.5 text-fg-subtle",
                            labelPlace === "before" && "right-full mr-1.5 text-fg-subtle",
                            labelPlace === "inside" && "right-1.5 font-medium text-background",
                          )}
                        >
                          {unknownEnd ? "no end reported" : formatDuration(bar.durationMs)}
                          {bar.open && !unknownEnd && "…"}
                        </span>
                      </div>
                    </TooltipTrigger>
                    <TooltipContent side="top" className="flex flex-col gap-0.5">
                      <span className="font-mono">{step.name}</span>
                      <span>
                        {status.label} · {unknownEnd ? "no end reported" : bar.open ? `running for ${formatDuration(bar.durationMs)}` : formatDuration(step.duration_ms)}
                      </span>
                      <span className="opacity-70">starts at +{formatDuration(step.offset_ms)}</span>
                    </TooltipContent>
                  </Tooltip>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
