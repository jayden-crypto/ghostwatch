/**
 * The rules of the control bar (contract §13, §14): which actions each state allows, who may use them,
 * what a state means for the agent, and how a request is retried without counting twice.
 */
import { isApiError } from "@/lib/api/errors";
import type { ControlState, Intervention, InterventionAction, ParticipantRef, RunControl, ShareSession } from "@/lib/api/types";

/** Contract §13, "Allowed transitions". */
export function allows(action: InterventionAction, state: ControlState): boolean {
  switch (action) {
    case "pause":
      return state === "running" || state === "resume_requested" || state === "pause_expired";
    case "resume":
      return state === "pause_requested" || state === "paused" || state === "pause_expired";
    case "instruct":
      return true;
  }
}

/**
 * Where this page's person stands. Decided by participant id, never by role: a controller link gives
 * the right to have control, and `RunControl.controller` says who has it.
 */
export type Standing = "in_control" | "not_in_control" | "viewer";

export function standingOf(session: ShareSession, control: RunControl): Standing {
  if (session.participant.role !== "controller") return "viewer";
  return control.controller?.id === session.participant.id ? "in_control" : "not_in_control";
}

/** What the control state means for the agent; null when it is simply running. */
export function stateNote(control: RunControl): string | null {
  switch (control.state) {
    case "pause_requested":
      return "Pause requested. The agent keeps going until its next checkpoint, and holds there.";
    case "paused":
      return control.held_before
        ? `Paused right before ${control.held_before.name}. Resuming runs it.${
            control.held_before.step_type === "tool_call"
              ? " But if there is an instruction the agent hasn't read, a tool with side effects is cancelled instead."
              : ""
          }`
        : "Paused. The agent is held at a checkpoint.";
    case "resume_requested":
      return "Resume requested. The agent stays held until it picks this up.";
    case "pause_expired":
      return "The pause ran out. Steps without side effects carry on, and tools with side effects stay blocked until someone resumes.";
    default:
      return null;
  }
}

/**
 * A `client_request_id`: 32 hex characters. `crypto.randomUUID` is missing on plain-HTTP origins other
 * than localhost (a phone on the tunnel's address may be one); `getRandomValues` is not.
 */
export function newRequestId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/**
 * No answer arrived, or none that could be read (a timeout, a lost connection, a 5xx from the forwarder
 * or tunnel, a body that isn't the contract's), so the request may or may not have been applied. It is retried with the same `client_request_id`, which the server
 * answers with the original row instead of acting twice.
 */
export const unanswered = (error: unknown) =>
  isApiError(error) &&
  (error.code === "network_error" || error.code === "invalid_response" || (error.status !== null && error.status >= 500));

/**
 * Who has control, as a not_in_control refusal's `details.controller` says: null when nobody has it,
 * undefined when the details don't say.
 */
export function controllerNamed(details: unknown): ParticipantRef | null | undefined {
  if (typeof details !== "object" || details === null || Array.isArray(details) || !("controller" in details)) return undefined;
  const controller = (details as { controller: unknown }).controller;
  if (controller === null) return null;
  if (typeof controller !== "object" || Array.isArray(controller)) return undefined;
  const { id, display_name } = controller as Partial<ParticipantRef>;
  return typeof id === "string" && typeof display_name === "string" ? (controller as ParticipantRef) : undefined;
}

/** Why a request was refused, for the person who sent it. */
export function refusal(error: unknown): string {
  if (!isApiError(error)) return "Something went wrong sending this.";
  switch (error.code) {
    case "network_error":
      return "No answer from the server, so it may or may not have arrived. Trying again sends the same request, so it can't count twice.";
    case "forbidden":
      return "A viewer link can't pause, resume or instruct the run.";
    case "not_in_control":
      return controllerNamed(error.details) === null
        ? "Nobody has control of this run now, so this was not sent."
        : "Someone else has control of this run now, so this was not sent.";
    case "invalid_control_transition":
      return "The run's state changed before this arrived, so nothing was done. The buttons now show what is possible.";
    case "execution_already_terminal":
      return "The run has already ended, so nothing was done.";
    case "run_not_controllable":
      return "This run can't be controlled.";
    case "unauthorized":
      return "This link was revoked or has expired.";
    default:
      return unanswered(error)
        ? "The server did not answer properly, so it may or may not have arrived. Trying again sends the same request, so it can't count twice."
        : error.message;
  }
}

/** The stages of an instruction that it has reached, in order, with when it reached each. */
export interface Stage {
  label: "Sent" | "Delivered" | "Confirmed" | "Read";
  hint: string;
  at: string | null;
}

export function stagesOf(row: Intervention): Stage[] {
  return [
    { label: "Sent", hint: "Ghostwatch has it.", at: row.created_at },
    { label: "Delivered", hint: "The agent fetched it.", at: row.delivered_at },
    { label: "Confirmed", hint: "The agent reported receiving it.", at: row.confirmed_at },
    { label: "Read", hint: "The agent read it at a checkpoint.", at: row.read_at },
  ];
}
