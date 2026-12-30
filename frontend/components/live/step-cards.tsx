"use client";

/**
 * The steps of a run as cards, after the run-page design of 2026-12-28: one card per step that the agent gave a title
 * (`metadata.title`) and one line per step inside it. What a card says at the right is `metadata.summary`. Both are the
 * agent's own words; nothing here reads meaning into a step's name, input or output.
 *
 * A card is open while its step is running, and closed once it has ended, unless somebody opened or closed it.
 */
import { ChevronRight, Pause } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { Duration } from "@/components/data/values";
import type { Checkpoint, ID, Step } from "@/lib/api/types";
import { stepStatusMeta, TONE_TEXT } from "@/lib/enums";
import { stepSummaryOf, stepTitleOf } from "@/lib/json";
import type { TraceNode } from "@/lib/trace/tree";
import { cn } from "@/lib/utils";

function StatusIcon({ step }: { step: Step }) {
  const status = stepStatusMeta(step);
  const Icon = status.icon;
  return (
    <span title={status.label} className="shrink-0">
      <Icon className={cn("size-4", TONE_TEXT[status.tone], status.spin && "animate-spin [animation-duration:1.4s]")} aria-hidden="true" />
      <span className="sr-only">{status.label}</span>
    </span>
  );
}

/** The step a pause holds back: the next line, not started yet. */
export function HeldStep({ step, className }: { step: Checkpoint; className?: string }) {
  return (
    <p data-testid="held-step" className={cn("flex shrink-0 items-center gap-3 rounded-[9px] bg-timed-out/15 px-3 py-2 text-xs", className)}>
      <span className="min-w-0 truncate font-mono text-13 font-medium">{step.name}</span>
      <span className="text-fg-muted">Not started</span>
      <span className="ml-auto inline-flex items-center gap-1.5 text-timed-out">
        <Pause className="size-3 fill-current" aria-hidden="true" />
        Held
      </span>
    </p>
  );
}

/** How long a step has taken; for a running one, until now. An end that was never reported leaves it unknown. */
const tookMs = (step: Step, nowOffset: number | null): number | null =>
  step.status === "running" ? (nowOffset === null ? null : Math.max(0, nowOffset - step.offset_ms)) : step.duration_ms;

function StepLine({ node, depth, nowOffset, selectedId, onSelect }: LineProps & { depth: number }) {
  const { step } = node;
  const title = stepTitleOf(step);
  return (
    <>
      <li>
        <button
          type="button"
          aria-current={step.id === selectedId || undefined}
          onClick={() => onSelect(step.id)}
          className="flex min-h-8 w-full items-center gap-3 rounded-lg px-3 py-1 text-left hover:bg-raised/70 aria-[current]:bg-raised"
          style={{ paddingLeft: 12 + depth * 16 }}
        >
          <StatusIcon step={step} />
          <span className={cn("max-w-[60%] min-w-0 shrink-0 truncate font-mono text-xs", step.status === "failed" && "text-failed")}>{step.name}</span>
          <span className="min-w-0 flex-1 truncate text-xs text-fg-muted">{stepSummaryOf(step) ?? title}</span>
          <Duration ms={tookMs(step, nowOffset)} className="shrink-0 text-fg-subtle" />
        </button>
      </li>
      {node.children.map((child) => (
        <StepLine key={child.step.id} node={child} depth={depth + 1} nowOffset={nowOffset} selectedId={selectedId} onSelect={onSelect} />
      ))}
    </>
  );
}

interface LineProps {
  node: TraceNode;
  nowOffset: number | null;
  selectedId: ID | null;
  onSelect: (stepId: ID) => void;
}

function Card({ open, onToggle, held, ...line }: LineProps & { open: boolean; onToggle: () => void; held: ReactNode }) {
  const { step, children } = line.node;
  const summary = stepSummaryOf(step);
  return (
    <li data-testid="step-card" className="border-t border-line-subtle first:border-t-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className="flex min-h-11 w-full items-center gap-3 px-4 py-2 text-left hover:bg-raised/50 focus-visible:-outline-offset-2"
      >
        <StatusIcon step={step} />
        <span className="min-w-0 shrink-0 text-sm font-medium wrap-anywhere max-md:shrink">{stepTitleOf(step)}</span>
        <span className="min-w-0 flex-1 text-right text-xs text-fg-muted wrap-anywhere">{summary}</span>
        <ChevronRight className={cn("size-3.5 shrink-0 text-fg-subtle transition-transform duration-150", open && "rotate-90")} aria-hidden="true" />
      </button>
      {(open || held) && (
        <div className="px-2 pb-2 md:pl-8">
          {open && (
            <ul aria-label={`Steps of ${stepTitleOf(step)}`}>
              {children.map((child) => (
                <StepLine key={child.step.id} {...line} node={child} depth={0} />
              ))}
            </ul>
          )}
          {held}
        </div>
      )}
    </li>
  );
}

export function StepCards({
  roots,
  held,
  nowOffset,
  selectedId,
  onSelect,
  followEnd,
}: {
  roots: TraceNode[];
  held: Checkpoint | null;
  /** "Now" in ms from the run's start; null once it has ended. */
  nowOffset: number | null;
  selectedId: ID | null;
  onSelect: (stepId: ID) => void;
  /** Keep the newest step in view, unless the reader has scrolled up. */
  followEnd: boolean;
}) {
  const [chosen, setChosen] = useState<ReadonlyMap<ID, boolean>>(new Map());
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLUListElement>(null);
  const atEnd = useRef(true);
  useEffect(() => {
    const element = scroller.current;
    if (!followEnd || !element || !content.current) return;
    const toEnd = () => {
      if (atEnd.current) element.scrollTop = element.scrollHeight;
    };
    toEnd();
    const watch = new ResizeObserver(toEnd);
    watch.observe(element);
    watch.observe(content.current);
    return () => watch.disconnect();
  }, [followEnd]);

  const last = roots[roots.length - 1];
  const line = { nowOffset, selectedId, onSelect };
  // The next step belongs to the card that is still running. Between two cards it stands on its own.
  const inLast = held !== null && last?.step.status === "running" && stepTitleOf(last.step) !== null;
  return (
    <div
      ref={scroller}
      data-testid="step-cards"
      className="h-full overflow-y-auto px-4 pb-4 md:px-6"
      onScroll={({ currentTarget: { scrollHeight, scrollTop, clientHeight } }) => {
        atEnd.current = scrollHeight - scrollTop - clientHeight < 40;
      }}
    >
      <ul ref={content} aria-label="Steps of the run" className="mx-auto w-full max-w-3xl overflow-hidden rounded-xl border border-line-subtle bg-surface">
        {roots.map((node) => {
          const { step } = node;
          if (stepTitleOf(step) === null)
            return (
              <li key={step.id} className="border-t border-line-subtle p-1 first:border-t-0">
                <ul>
                  <StepLine node={node} depth={0} {...line} />
                </ul>
              </li>
            );
          const open = chosen.get(step.id) ?? step.status === "running";
          return (
            <Card
              key={step.id}
              node={node}
              {...line}
              open={open}
              onToggle={() => setChosen((current) => new Map(current).set(step.id, !open))}
              held={inLast && node === last ? <HeldStep step={held} className="mt-1" /> : null}
            />
          );
        })}
        {held && !inLast && (
          <li className="border-t border-line-subtle p-2">
            <HeldStep step={held} />
          </li>
        )}
      </ul>
    </div>
  );
}
