"use client";

/**
 * One query of the live view, kept in step with the run's hints (contract §13, client rules). The trace
 * follows `last_seq`; `/share/control` and `/share/interventions` follow `control_revision`.
 *
 * - A hint whose mark differs from the one the data on screen was asked for refetches it, at most once
 *   per REFETCH_GAP_MS.
 * - A refetch still on its way is left to finish: cancelling it for the next hint would, on a connection
 *   slower than the gap, mean none ever lands. When it lands and a newer hint came meanwhile, one more
 *   refetch catches up.
 * - Whether the data is behind is decided from what was asked for, not from the hint before, so a
 *   refetch that failed is tried again on the next hint (pings included).
 * - After the last hint (the run ended) nothing else prompts a refetch, so it is retried every
 *   RETRY_ENDED_MS until it lands. That matters most for control: the end is when unconfirmed requests
 *   become `not_applied` and a hold is cleared.
 */
import { useQuery, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { useCallback, useEffect, useRef } from "react";

import type { StreamHint } from "@/lib/api/types";

/** The least time between two refetches of one query caused by hints. */
export const REFETCH_GAP_MS = 1_000;
/** How often a query is retried after the run ended, while it is still behind the last hint. */
export const RETRY_ENDED_MS = 3_000;

/** Runs `fn` at most once per `gap` ms; a call inside the gap runs once when it is over. */
export function useThrottled(fn: () => void, gap: number): () => void {
  const last = useRef(0);
  const pending = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const latest = useRef(fn);
  useEffect(() => {
    latest.current = fn;
  }, [fn]);
  useEffect(() => () => clearTimeout(pending.current), []);
  return useCallback(() => {
    if (pending.current !== undefined) return;
    const wait = last.current + gap - Date.now();
    const run = () => {
      pending.current = undefined;
      last.current = Date.now();
      latest.current();
    };
    if (wait <= 0) run();
    else pending.current = setTimeout(run, wait);
  }, [gap]);
}

export interface SyncedQueryOptions<T> {
  /** Must be stable (memoized) for the life of the view. */
  key: QueryKey;
  fetch: () => Promise<T>;
  /** The part of a hint this query follows. Must be stable, e.g. defined at module level. */
  markOf: (hint: StreamHint) => string;
  /** The newest hint, shared by every query of the view. Must be stable. */
  latest: () => StreamHint | null;
  /** True once the hint sync saw the run end. */
  ended: boolean;
}

export interface SyncedQuery<T> {
  query: ReturnType<typeof useQuery<T>>;
  /** Call on every hint, once `latest` returns it. */
  onHint: () => void;
  /** Refetches at once, replacing a request on its way (it may hang, e.g. on a phone after a call). */
  reload: () => void;
  /** Refetches without a hint, at most once per REFETCH_GAP_MS. A request on its way is left to finish. */
  refresh: () => void;
}

export function useSyncedQuery<T>({ key, fetch, markOf, latest, ended }: SyncedQueryOptions<T>): SyncedQuery<T> {
  const queryClient = useQueryClient();
  /** The mark of the newest hint when the data on screen was asked for. */
  const fetchedFor = useRef<string | null>(null);
  const query = useQuery({
    queryKey: key,
    queryFn: async () => {
      const hint = latest();
      const asked = hint === null ? null : markOf(hint);
      const result = await fetch();
      fetchedFor.current = asked;
      return result;
    },
  });

  const isBehind = useCallback(() => {
    const hint = latest();
    if (hint === null) return false;
    const state = queryClient.getQueryState(key);
    if (state?.status === "error") return true;
    return state?.data !== undefined && fetchedFor.current !== markOf(hint);
  }, [queryClient, key, markOf, latest]);

  const refetch = useThrottled(
    useCallback(() => void queryClient.invalidateQueries({ queryKey: key }, { cancelRefetch: false }), [queryClient, key]),
    REFETCH_GAP_MS,
  );

  // A hint that came while a refetch was on its way is caught up once that refetch lands.
  const landed = query.dataUpdatedAt;
  useEffect(() => {
    if (landed && isBehind()) refetch();
  }, [landed, isBehind, refetch]);

  useEffect(() => {
    if (!ended) return;
    const timer = setInterval(() => {
      if (isBehind()) refetch();
    }, RETRY_ENDED_MS);
    return () => clearInterval(timer);
  }, [ended, isBehind, refetch]);

  const onHint = useCallback(() => {
    if (isBehind()) refetch();
  }, [isBehind, refetch]);
  const reload = useCallback(() => void queryClient.invalidateQueries({ queryKey: key }), [queryClient, key]);

  return { query, onHint, reload, refresh: refetch };
}
