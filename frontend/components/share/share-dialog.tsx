"use client";

/**
 * Sharing a run (plan A1, contract §14): create viewer and controller links, copy one, see the run's
 * links, and revoke one.
 *
 * - The server decides what may be created. The dialog shows its refusal as it is, and for
 *   `controller_link_exists` marks the link that is in the way.
 * - A new link's address holds its token, which the API returns once. It lives in this dialog's state
 *   and in nothing else, so closing the dialog drops it for good.
 * - `join_url` is null when the backend has no public origin. Then only `join_path` is shown: the share
 *   page runs on its own origin, which this page doesn't know.
 */
import { Link2, Share2 } from "lucide-react";
import { useId, useState } from "react";

import { CopyButton, Timestamp } from "@/components/data/values";
import { ErrorState } from "@/components/data/states";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/errors";
import { useCreateShareLink, useRevokeShareLink, useShareLinks } from "@/lib/api/share-link-hooks";
import type { ExecutionSummary, ID, ParticipantRef, ShareLink, ShareLinkCreated, ShareRole } from "@/lib/api/types";
import { shortId } from "@/lib/format";
import { createRefusalOf, linkStateOf, ROLE_LABEL } from "@/lib/share/links";
import { cn } from "@/lib/utils";

const ROLE_HINT: Record<ShareRole, string> = {
  viewer: "Watch the run as it happens.",
  controller: "Also pause, resume and instruct the run.",
};

/** A name as the person typed it: never checked. */
function TypedName({ person }: { person: ParticipantRef }) {
  return (
    <>
      <span className="font-medium text-fg">{person.display_name}</span> <span className="text-fg-subtle">(name not verified)</span>
    </>
  );
}

function CreatedLink({ created, onAnother }: { created: ShareLinkCreated; onAnother: () => void }) {
  const fieldId = useId();
  const address = created.join_url ?? created.join_path;
  return (
    <div data-testid="created-link" className="flex flex-col gap-2 rounded-lg border border-completed/40 px-3 py-2.5">
      <label htmlFor={fieldId} className="text-sm font-medium">
        {ROLE_LABEL[created.link.role]} link created
      </label>
      <div className="flex items-center gap-1.5">
        <Input id={fieldId} readOnly value={address} onFocus={(event) => event.currentTarget.select()} className="font-mono text-xs" />
        <CopyButton value={address} label="link" className="size-7" />
      </div>
      <p className="text-xs text-fg-muted">
        Copy it now: this is the only time it is shown, and the server keeps no copy of it. Anyone who has it can join until it expires (
        <Timestamp value={created.link.expires_at} />) or is revoked.
      </p>
      {created.join_url === null && (
        <p className="text-xs text-timed-out">
          No public address is set on the backend (<code className="font-mono">SHARE_PUBLIC_ORIGIN</code>), so this is only the path. Put the
          share page&apos;s address in front of it.
        </p>
      )}
      <div>
        <Button type="button" variant="ghost" size="sm" onClick={onAnother}>
          Create another
        </Button>
      </div>
    </div>
  );
}

type CreateMutation = ReturnType<typeof useCreateShareLink>;

function CreateForm({ execution, create }: { execution: Pick<ExecutionSummary, "id" | "status">; create: CreateMutation }) {
  const [role, setRole] = useState<ShareRole>("viewer");
  const [label, setLabel] = useState("");
  const labelId = useId();
  const ended = execution.status !== "running";

  if (create.data) {
    return (
      <CreatedLink
        created={create.data}
        onAnother={() => {
          create.reset();
          setLabel("");
        }}
      />
    );
  }
  const refusal = create.error ? createRefusalOf(create.error) : null;
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        const trimmed = label.trim();
        create.mutate(trimmed ? { role, label: trimmed } : { role });
      }}
    >
      <fieldset className="grid grid-cols-2 gap-2">
        <legend className="mb-2 text-xs font-medium text-fg-muted">Who it is for</legend>
        {(["viewer", "controller"] as const).map((option) => {
          const disabled = option === "controller" && ended;
          return (
            <label
              key={option}
              title={disabled ? "The run has ended. Only viewer links can be made for it." : undefined}
              className={cn(
                "relative flex flex-col gap-0.5 rounded-lg border px-3 py-2 text-sm transition-colors duration-150 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring/60",
                disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer",
                role === option ? "border-fg/50 bg-raised" : "border-line hover:bg-raised/60",
              )}
            >
              <input
                type="radio"
                name="share-role"
                value={option}
                checked={role === option}
                disabled={disabled}
                onChange={() => setRole(option)}
                className="sr-only"
              />
              <span className="font-medium">{ROLE_LABEL[option]}</span>
              <span className="text-xs text-fg-muted">{ROLE_HINT[option]}</span>
            </label>
          );
        })}
      </fieldset>
      <div className="grid gap-1.5">
        <label htmlFor={labelId} className="text-xs font-medium text-fg-muted">
          Label <span className="font-normal text-fg-subtle">(optional, only shown here)</span>
        </label>
        <Input id={labelId} value={label} onChange={(event) => setLabel(event.target.value)} placeholder="For example: on-call channel" maxLength={200} />
      </div>
      {refusal && (
        <div role="alert" className="rounded-lg border border-failed/40 px-3 py-2.5">
          <p className="text-sm font-medium">{refusal.title}</p>
          <p className="mt-0.5 text-xs text-fg-muted">{refusal.detail}</p>
          {refusal.code && <p className="mt-1 font-mono text-[11px] text-fg-subtle">{refusal.code}</p>}
        </div>
      )}
      <div>
        <Button type="submit" size="sm" disabled={create.isPending}>
          <Link2 aria-hidden="true" />
          {create.isPending ? "Creating…" : `Create ${ROLE_LABEL[role].toLowerCase()} link`}
        </Button>
      </div>
    </form>
  );
}

function LinkRow({ link, executionId, blocking, now }: { link: ShareLink; executionId: ID; blocking: boolean; now: number }) {
  const [confirming, setConfirming] = useState(false);
  const revoke = useRevokeShareLink(executionId);
  const state = linkStateOf(link, now);
  const people = link.participant_count === 1 ? "1 person joined" : `${link.participant_count} people joined`;
  return (
    <li
      data-testid="share-link"
      data-state={state}
      data-blocking={blocking || undefined}
      className={cn("flex flex-col gap-1.5 px-3 py-2.5 text-sm", blocking && "bg-failed/[0.06]")}
    >
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className="font-medium">{ROLE_LABEL[link.role]}</span>
        {/* A label is free text up to 200 characters, so it may have no spaces: it breaks anywhere. */}
        <span className="min-w-0 text-fg-muted wrap-anywhere">{link.label ?? <span className="text-fg-subtle">No label</span>}</span>
        <span className="font-mono text-[11px] text-fg-subtle" title={link.id}>
          {shortId(link.id)}
        </span>
        <span className="ml-auto text-xs">
          {state === "active" && (
            <span className="text-completed">
              Active, expires <Timestamp value={link.expires_at} />
            </span>
          )}
          {state === "expired" && (
            <span className="text-fg-subtle">
              Expired <Timestamp value={link.expires_at} />
            </span>
          )}
          {state === "revoked" && (
            <span className="text-fg-subtle">
              Revoked <Timestamp value={link.revoked_at} />
            </span>
          )}
        </span>
      </div>
      <p className="text-xs text-fg-muted">
        {people}
        {link.claimed_by && (
          <>
            {" "}
            · used by <TypedName person={link.claimed_by} />
          </>
        )}
        {" "}
        · created <Timestamp value={link.created_at} />
      </p>
      {blocking && <p className="text-xs text-failed">This is the controller link in the way. Revoke it to make a new one.</p>}
      {state === "active" && !confirming && (
        <div>
          <Button type="button" variant="outline" size="sm" onClick={() => setConfirming(true)}>
            Revoke
          </Button>
        </div>
      )}
      {state === "active" && confirming && (
        <div role="group" aria-label="Confirm revoking this link" className="flex flex-col gap-2 rounded-md border border-failed/40 px-3 py-2">
          <p className="text-xs">
            Revoke this link? It stops working at once: people on it are signed out at their next request, and it can&apos;t be turned back on.
            {link.role === "controller" && " If one of them has control of the run, nobody has it afterwards."}
          </p>
          <div className="flex gap-2">
            <Button type="button" variant="destructive" size="sm" disabled={revoke.isPending} onClick={() => revoke.mutate(link.id)}>
              {revoke.isPending ? "Revoking…" : "Revoke link"}
            </Button>
            <Button type="button" variant="ghost" size="sm" disabled={revoke.isPending} onClick={() => setConfirming(false)}>
              Keep it
            </Button>
          </div>
          {revoke.error && (
            <p role="alert" className="text-xs text-failed">
              The link could not be revoked: {errorMessage(revoke.error)}
            </p>
          )}
        </div>
      )}
    </li>
  );
}

function LinkList({ executionId, blockingId }: { executionId: ID; blockingId: string | null }) {
  const links = useShareLinks(executionId);
  if (links.isPending) {
    return (
      <div className="flex flex-col gap-2" aria-busy="true" aria-label="Loading the links">
        <Skeleton className="h-12 w-full" />
        <Skeleton className="h-12 w-full" />
      </div>
    );
  }
  if (links.isError) return <ErrorState compact error={links.error} onRetry={() => void links.refetch()} title="The links could not be loaded" />;
  const page = links.data;
  if (page.items.length === 0) return <p className="text-sm text-fg-muted">This run has no links yet.</p>;
  return (
    <>
      <ul className="flex flex-col divide-y divide-line-subtle rounded-lg border border-line-subtle">
        {page.items.map((link) => (
          // The list is fetched every few seconds, so its fetch time is a close enough clock for "expired".
          <LinkRow key={link.id} link={link} executionId={executionId} blocking={link.id === blockingId} now={links.dataUpdatedAt} />
        ))}
      </ul>
      {page.total > page.items.length && (
        <p className="text-xs text-fg-subtle">
          Showing the first {page.items.length} of {page.total}.
        </p>
      )}
    </>
  );
}

function ShareBody({ execution }: { execution: Pick<ExecutionSummary, "id" | "status"> }) {
  const create = useCreateShareLink(execution.id);
  // For controller_link_exists: the link in the way, marked in the list.
  const blockingId = create.error ? createRefusalOf(create.error).linkId : null;
  return (
    <div className="flex flex-col gap-5">
      <CreateForm execution={execution} create={create} />
      <section aria-labelledby="share-links-heading" className="flex flex-col gap-2">
        <h3 id="share-links-heading" className="text-xs font-medium text-fg-muted">
          Links for this run
        </h3>
        <LinkList executionId={execution.id} blockingId={blockingId} />
      </section>
    </div>
  );
}

/** The trace header's Share button, with the dialog it opens. */
export function ShareButton({ execution }: { execution: Pick<ExecutionSummary, "id" | "status"> }) {
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          <Share2 aria-hidden="true" />
          Share
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>Share this run</DialogTitle>
          <DialogDescription>
            People open a link on the share page to watch <code className="font-mono text-xs">{shortId(execution.id)}</code> live. They type a name
            to join, which nobody checks.
          </DialogDescription>
        </DialogHeader>
        {/* Mounted with the dialog, so a new link's address is gone once it closes. */}
        <ShareBody execution={execution} />
      </DialogContent>
    </Dialog>
  );
}
