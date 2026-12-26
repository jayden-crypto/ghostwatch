"use client";

/**
 * The way into a shared run (plan A2): read the link's token from the URL fragment, ask for a name,
 * join, then drop the fragment from the address bar.
 *
 * The token lives only in this component's memory and in the fragment until the join succeeds. It is
 * never put in a query string, a query key, a log line or an error message.
 */
import { Loader2, TriangleAlert } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api/errors";
import { shareApi } from "@/lib/api/share-client";
import type { ShareSession } from "@/lib/api/types";
import { readShareToken, withoutFragment } from "@/lib/live/fragment";

export const MAX_NAME_LENGTH = 40;

type Phase =
  | { kind: "checking" }
  | { kind: "unreachable"; message: string }
  | { kind: "no-link" }
  | { kind: "join"; token: string; earlier: ShareSession | null }
  | { kind: "joined"; session: ShareSession };

/** What a failed join means for the person in front of the page. */
function joinErrorMessage(error: unknown): { field: string | null; form: string | null } {
  if (!(error instanceof ApiError)) return { field: null, form: "Something went wrong. Try again." };
  switch (error.code) {
    case "unauthorized":
      return {
        field: null,
        form: "This link doesn't work any more. It may be mistyped, expired or revoked. Ask whoever shared it for a new one.",
      };
    case "controller_link_claimed":
      return {
        field: null,
        form: "Somebody has already joined with this controller link. Ask whoever shared it for a viewer link or a new controller link.",
      };
    case "validation_error": {
      const details = Array.isArray(error.details) ? error.details : [];
      for (const detail of details) {
        if (typeof detail !== "object" || detail === null || Array.isArray(detail)) continue;
        const { loc, msg } = detail;
        if (Array.isArray(loc) && loc.includes("display_name") && typeof msg === "string") return { field: msg, form: null };
      }
      return { field: null, form: error.message };
    }
    default:
      return { field: null, form: error.message };
  }
}

export function LiveEntry() {
  const [phase, setPhase] = useState<Phase>({ kind: "checking" });
  const generation = useRef(0);

  /** Works out what to show. Only the latest call may change the page: a slower earlier one is dropped. */
  const check = useCallback(async () => {
    const mine = ++generation.current;
    const show = (next: Phase) => {
      if (mine === generation.current) setPhase(next);
    };
    const token = readShareToken(window.location.hash);
    let earlier: ShareSession | null = null;
    try {
      earlier = await shareApi.session();
    } catch (error) {
      // 401 means this browser has no seat yet, which is the usual case. Anything else is an outage.
      if (!(error instanceof ApiError && error.code === "unauthorized")) {
        show({ kind: "unreachable", message: error instanceof Error ? error.message : "Could not reach the share server." });
        return;
      }
    }
    if (token) show({ kind: "join", token, earlier });
    else show(earlier ? { kind: "joined", session: earlier } : { kind: "no-link" });
  }, []);

  const recheck = useCallback(() => {
    setPhase({ kind: "checking" });
    void check();
  }, [check]);

  useEffect(() => {
    void check();
    // A link pasted into the address bar of an open /live tab changes only the fragment: no reload.
    window.addEventListener("hashchange", recheck);
    return () => {
      generation.current += 1; // an answer that arrives after unmount changes nothing
      window.removeEventListener("hashchange", recheck);
    };
  }, [check, recheck]);

  const joined = useCallback((session: ShareSession) => {
    window.history.replaceState(window.history.state, "", withoutFragment(window.location));
    setPhase({ kind: "joined", session });
  }, []);

  switch (phase.kind) {
    case "checking":
      return (
        <p role="status" className="flex items-center gap-2 text-sm text-fg-muted">
          <Loader2 className="size-4 animate-spin" aria-hidden />
          Opening the shared run…
        </p>
      );
    case "unreachable":
      return (
        <Panel title="The share server isn't answering">
          <p className="text-sm text-fg-muted">{phase.message}</p>
          <Button className="mt-4" size="sm" onClick={recheck}>
            Try again
          </Button>
        </Panel>
      );
    case "no-link":
      return (
        <Panel title="Open the link you were sent">
          <p className="text-sm text-fg-muted">
            This page shows one shared run. To join it, open the whole link you were given: it ends in{" "}
            <code className="font-mono text-fg">#t=</code> followed by a code.
          </p>
        </Panel>
      );
    case "join":
      return <JoinForm token={phase.token} earlier={phase.earlier} onJoined={joined} />;
    case "joined":
      return <Joined session={phase.session} />;
  }
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mx-auto max-w-md rounded-lg border border-line bg-surface p-6">
      <h1 className="text-base font-semibold">{title}</h1>
      <div className="mt-2">{children}</div>
    </section>
  );
}

function JoinForm({
  token,
  earlier,
  onJoined,
}: {
  token: string;
  earlier: ShareSession | null;
  onJoined: (session: ShareSession) => void;
}) {
  const nameId = useId();
  const hintId = useId();
  const errorId = useId();
  const [name, setName] = useState(earlier?.participant.display_name ?? "");
  const [pending, setPending] = useState(false);
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = name.trim();
    if (trimmed.length < 1 || trimmed.length > MAX_NAME_LENGTH) {
      setFieldError(`Type a name of 1 to ${MAX_NAME_LENGTH} characters.`);
      setFormError(null);
      return;
    }
    setPending(true);
    setFieldError(null);
    setFormError(null);
    try {
      onJoined(await shareApi.join(token, { display_name: trimmed }));
    } catch (error) {
      const message = joinErrorMessage(error);
      setFieldError(message.field);
      setFormError(message.form);
      setPending(false);
    }
  }

  return (
    <Panel title="Join a shared run">
      <form onSubmit={(event) => void submit(event)} noValidate>
        {earlier && <EarlierSeat session={earlier} />}
        <label htmlFor={nameId} className="text-sm font-medium">
          Your name
        </label>
        <Input
          id={nameId}
          className="mt-1.5"
          value={name}
          maxLength={MAX_NAME_LENGTH}
          autoComplete="nickname"
          autoFocus
          aria-describedby={fieldError ? `${hintId} ${errorId}` : hintId}
          aria-invalid={fieldError ? true : undefined}
          onChange={(event) => setName(event.target.value)}
        />
        <p id={hintId} className="mt-1.5 text-xs text-fg-subtle">
          Others on this run see it. Not verified: anyone can type any name.
        </p>
        {fieldError && (
          <p id={errorId} className="mt-1.5 text-xs text-failed">
            {fieldError}
          </p>
        )}
        {formError && (
          <p role="alert" className="mt-3 text-sm text-failed">
            {formError}
          </p>
        )}
        <Button type="submit" className="mt-4" size="sm" disabled={pending}>
          {pending && <Loader2 className="size-4 animate-spin" aria-hidden />}
          Join
        </Button>
      </form>
    </Panel>
  );
}

/**
 * This browser already has a seat. One browser holds one seat (contract §13, Cookie): joining a
 * different link gives the old one up, and a controller seat can't be had back. The same link keeps
 * the seat and its first name. Which of the two this is, the page can't tell before the join.
 */
function EarlierSeat({ session }: { session: ShareSession }) {
  const name = <span className="text-fg">{session.participant.display_name}</span>;
  const sameLink = <>
      {"If it's the link you joined with before, you stay "}
      {name}
      {": a new name isn't used."}
    </>;
  if (session.participant.role === "controller") {
    return (
      <div role="note" className="mb-4 rounded-md border border-timed-out/50 p-3 text-sm text-fg-muted">
        <p className="flex gap-2 text-fg">
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-timed-out" aria-hidden />
          <span>
            You have a controller seat in this browser, as {name}. If this is a different link, joining it gives up that
            seat, and you can{"'"}t get it back.
          </span>
        </p>
        <p className="mt-2 pl-6">{sameLink}</p>
      </div>
    );
  }
  return (
    <p className="mb-3 text-sm text-fg-muted">
      This browser joined a run before as {name}. {sameLink}
    </p>
  );
}

function Joined({ session }: { session: ShareSession }) {
  const { participant, agent_name } = session;
  return (
    <Panel title={agent_name}>
      <p className="text-sm text-fg-muted">
        You joined as <span className="text-fg">{participant.display_name}</span>{" "}
        <span className="text-fg-subtle">(name not verified)</span>, with a {participant.role} link.
      </p>
      <p className="mt-3 text-sm text-fg-muted">The live view of the run is not implemented yet.</p>
    </Panel>
  );
}
