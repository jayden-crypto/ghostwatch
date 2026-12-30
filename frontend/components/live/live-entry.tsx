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

import { BrandMark } from "@/components/live/brand";
import { LiveModeBadge } from "@/components/live/live-mode-badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { LiveRun } from "@/components/live/live-run";
import { ApiError, fieldProblem } from "@/lib/api/errors";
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
    case "validation_error": {
      const field = fieldProblem(error, "display_name");
      return { field, form: field === null ? error.message : null };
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
        <p role="status" className="flex h-full items-center justify-center gap-2 p-6 text-sm text-fg-muted">
          <Loader2 className="size-4 animate-spin" aria-hidden />
          Opening the shared run…
        </p>
      );
    case "unreachable":
      return (
        <Panel title="The share server isn't answering">
          <p className="text-center text-sm text-fg-muted">{phase.message}</p>
          <Button className="mt-5 h-11.5 w-full rounded-xl text-base" onClick={recheck}>
            Try again
          </Button>
        </Panel>
      );
    case "no-link":
      return (
        <Panel title="Open the link you were sent">
          <p className="text-center text-sm text-fg-muted">
            This page shows one shared run. To join it, open the whole link you were given: it ends in{" "}
            <code className="font-mono text-fg">#t=</code> followed by a code.
          </p>
        </Panel>
      );
    case "join":
      return <JoinForm token={phase.token} earlier={phase.earlier} onJoined={joined} />;
    case "joined":
      // A new seat starts a new view: its own sync, hints and trace.
      return <LiveRun key={`${phase.session.execution_id}:${phase.session.participant.id}`} session={phase.session} />;
  }
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mx-auto flex min-h-full max-w-[448px] flex-col px-6 pt-3 pb-6">
      <div className="flex h-11 shrink-0 items-center">
        <LiveModeBadge />
      </div>
      <BrandMark className="mx-auto mt-8 size-19 shrink-0 sm:mt-11" />
      <h1 className="mt-6 text-center text-[28px] leading-tight font-semibold tracking-tight">{title}</h1>
      <div className="mt-3">{children}</div>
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
      <p className="mb-7 text-center text-sm text-fg-muted">
        See what the agent does while it does it, together with everybody else on the run. The person who sent the link chose
        whether you can also control it.
      </p>
      <form onSubmit={(event) => void submit(event)} noValidate>
        {earlier && <EarlierSeat session={earlier} />}
        <label htmlFor={nameId} className="text-sm font-medium">
          Your name
        </label>
        <Input
          id={nameId}
          className="mt-1.5 h-11.5 rounded-xl px-3.5 text-base md:text-base"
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
        <Button type="submit" className="mt-4 h-11.5 w-full rounded-xl text-base" disabled={pending}>
          {pending && <Loader2 className="size-4 animate-spin" aria-hidden />}
          Join
        </Button>
      </form>
    </Panel>
  );
}

/**
 * This browser already has a seat. One browser holds one seat (contract §13, Cookie): joining a
 * different link gives the old one up, and with it control of the run, if it had it. The same link keeps
 * the seat, its first name and its control. Which of the two this is, the page can't tell before the join.
 */
function EarlierSeat({ session }: { session: ShareSession }) {
  const name = <bdi className="text-fg wrap-anywhere">{session.participant.display_name}</bdi>;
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
            seat, and control of the run if you have it.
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
