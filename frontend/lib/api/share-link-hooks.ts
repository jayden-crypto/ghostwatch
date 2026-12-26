"use client";

/**
 * Share links of one execution, on the dashboard (contract §14). Kept apart from hooks.ts so this and
 * the audit timeline's hooks don't touch the same lines.
 *
 * The token in a `ShareLinkCreated` is shown once and never stored: the create mutation is dropped from
 * the mutation cache as soon as nothing shows it (`gcTime: 0`), and its answer never goes into a query.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "./client";
import type { ID, ShareLinkCreateBody } from "./types";
import { SHARE_LINK_PAGE } from "@/lib/share/links";

/** People joining change participant_count and claimed_by, so an open dialog asks again this often. */
export const SHARE_LINKS_POLL_MS = 5_000;

export const shareLinksKey = (executionId: ID) => ["executions", "share-links", executionId] as const;

export function useShareLinks(executionId: ID) {
  return useQuery({
    queryKey: shareLinksKey(executionId),
    queryFn: () => api.listShareLinks(executionId, { limit: SHARE_LINK_PAGE }),
    refetchInterval: SHARE_LINKS_POLL_MS,
  });
}

export function useCreateShareLink(executionId: ID) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ShareLinkCreateBody) => api.createShareLink(executionId, body),
    gcTime: 0,
    onSettled: () => client.invalidateQueries({ queryKey: shareLinksKey(executionId) }),
  });
}

export function useRevokeShareLink(executionId: ID) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (linkId: ID) => api.revokeShareLink(executionId, linkId),
    onSettled: () => client.invalidateQueries({ queryKey: shareLinksKey(executionId) }),
  });
}
