/**
 * The mock share world: share links, participants, run control and its simulated SDK, behind both
 * the dashboard's share and control endpoints (contract §14) and the share API (§13).
 *
 * One world serves both sides, so revoking a link in the dashboard cuts off its participants, and a
 * pause sent from the share page shows in the dashboard's audit. It follows the backend's rules
 * (`backend/app/services/share.py`, `control.py`, `handover.py` and `presence.py`): the order of the
 * checks, which states each action is allowed from, which requests are cancelled or not applied, who is
 * here, and who has control of the run and how it passes from one person to another.
 *
 * What is simulated:
 * - A simulated SDK runs every controllable run that is still running. Once a second it marks new
 *   requests delivered. A second later it applies them at a checkpoint and writes the `control.*`
 *   event that confirms each one into the run's event log, so every "confirmed" and "read" points
 *   at a real event. A pause that is not resumed expires after MAX_PAUSE_MS. The agent itself does
 *   not move: the run has no new steps.
 * - The stream sends `hello`, then `changed` at most every 250 ms when the hint changes, `ping`
 *   after 15 s without a frame, and `end` or `revoked`.
 * - Nothing runs until the share or control endpoints are first called, so pages that never call
 *   them see the fixtures unchanged.
 *
 * Seeded from the fixtures: links, participants, control and interventions of the two controllable
 * runs. The browser starts with the seat `share.session` describes, so the fixture controller link
 * rejoins as that participant. The fixture tokens always work. A link made here, and any seat taken
 * here, lasts until the page reloads: the world is rebuilt on every load.
 *
 * `share` is one browser, with one participant cookie. `browser()` opens another one on the same world,
 * so that tests can have two people on a run; the app itself only ever uses `share`.
 *
 * Debug override: `?__stream=silent` sends `hello` and then nothing, not even pings;
 * `?__stream=fail` never opens the stream. Both exercise the page's reconnect and polling.
 * `?__cards` gives the shared run an agent that names its steps, so the page shows them as cards.
 */
import { withTitledSteps } from "@/lib/trace/synthetic";
import { fixtures } from "@/mocks/fixtures";

import { ApiError, HTTP_STATUS } from "./errors";
import type { ShareApi, ShareStream, ShareStreamHandlers } from "./share-client";
import {
  INTERVENTION_ACTIONS,
  SHARE_ROLES,
  type Checkpoint,
  type ControlChange,
  type ControlChangeReason,
  type ControlRequest,
  type ControlState,
  type ErrorCode,
  type EventType,
  type ExecutionSummary,
  type ID,
  type Intervention,
  type InterventionCreateBody,
  type Json,
  type Page,
  type PageParams,
  type ParticipantRef,
  type Presence,
  type RunControl,
  type ShareLink,
  type ShareLinkCreateBody,
  type ShareLinkCreated,
  type ShareSession,
  type StoredEvent,
  type StreamHint,
  type StreamMessage,
  type Trace,
} from "./types";

export type StreamMode = "normal" | "silent" | "fail";

export interface ShareWorldOptions {
  /** The dashboard mock's tables. Shared, so a control event written here shows on both sides. */
  executions: ExecutionSummary[];
  traces: Map<ID, Trace>;
  events: Map<ID, Page<StoredEvent>>;
  /** How far the dashboard mock moved an execution's timestamps; the share rows of that run move with them. */
  shiftOf: (executionId: ID) => number;
  /** Wall-clock milliseconds. */
  now?: () => number;
  /** Milliseconds each share request waits. */
  latency?: () => number;
  /** True makes every share request fail, as `?__state=error` does. */
  failing?: () => boolean;
  streamMode?: () => StreamMode;
}

/** The dashboard's share and control endpoints. The caller has already checked that the execution exists. */
export interface ShareWorldDashboard {
  createLink(executionId: ID, body: ShareLinkCreateBody): ShareLinkCreated;
  listLinks(executionId: ID, params?: PageParams): Page<ShareLink>;
  revokeLink(executionId: ID, linkId: ID): ShareLink;
  control(executionId: ID): RunControl;
  interventions(executionId: ID, params?: PageParams): Page<Intervention>;
  controlChanges(executionId: ID, params?: PageParams): Page<ControlChange>;
  presence(executionId: ID): Presence;
}

export interface ShareWorld {
  dashboard: ShareWorldDashboard;
  /** This browser. */
  share: ShareApi;
  /** Another browser on the same world, with no seat yet. */
  browser(): ShareApi;
}

export const SDK_POLL_MS = 1_000;
export const MAX_PAUSE_MS = 60_000;
export const COALESCE_MS = 250;
export const PING_MS = 15_000;
/** How long a sign of life counts (backend presence.py `HERE_FOR_MS`); for the controller, the lease. */
export const HERE_FOR_MS = 30_000;
const DAY_MS = 24 * 3_600_000;

const ALLOWED_FROM: Partial<Record<InterventionCreateBody["action"], readonly ControlState[]>> = {
  pause: ["running", "resume_requested", "pause_expired"],
  resume: ["pause_requested", "paused", "pause_expired"],
};
const REQUESTED_STATE: Partial<Record<InterventionCreateBody["action"], ControlState>> = {
  pause: "pause_requested",
  resume: "resume_requested",
};
const UNCONFIRMED = new Set(["sent", "delivered"]);

const fail = (code: ErrorCode, message: string, details: Json = null): never => {
  throw new ApiError(code, message, HTTP_STATUS[code], details);
};

/** A body the backend's schema rejects: 422, after the credential check (backend `_json_body`). */
const invalid = (field: string, msg: string): never =>
  fail("validation_error", "Request validation failed.", [{ loc: ["body", field], msg }]);

/** What the backend refuses in a name and a link label (`_readable` in schemas/run_control.py). */
const UNREADABLE = /[\p{Cc}\p{Zl}\p{Zp}\u202a-\u202e\u2066-\u2069]/u;
const CANT_CONTAIN = "can't contain line breaks, control characters or characters that change the text direction.";

const hex = (length: number) => Array.from({ length }, () => Math.floor(Math.random() * 16).toString(16)).join("");
const newId = (prefix: string) => `${prefix}_${hex(32)}`;
const newToken = () => {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  return `gws_${Array.from({ length: 43 }, () => alphabet[Math.floor(Math.random() * alphabet.length)]).join("")}`;
};

function paginate<T>(items: T[], params: PageParams = {}): Page<T> {
  const limit = Math.min(200, Math.max(1, Math.trunc(params.limit ?? 50)));
  const offset = Math.max(0, Math.trunc(params.offset ?? 0));
  return { items: items.slice(offset, offset + limit), total: items.length, limit, offset };
}

function streamModeFromUrl(): StreamMode {
  if (typeof window === "undefined") return "normal";
  const value = new URLSearchParams(window.location.search).get("__stream");
  return value === "silent" || value === "fail" ? value : "normal";
}

const cardsAsked = () => typeof window !== "undefined" && new URLSearchParams(window.location.search).has("__cards");

interface LinkRow {
  link: Omit<ShareLink, "claimed_by" | "participant_count">;
  /** Null for a seeded link whose token no fixture holds. */
  token: string | null;
  /** Participants the fixtures count but do not name. */
  unnamed: number;
}

interface Seat {
  ref: ParticipantRef;
  linkId: ID;
  /** client_request_id → the intervention it created. */
  requests: Map<string, Intervention>;
  /** The last join, heartbeat or other POST. Null for a seeded seat: nobody has been seen on it. */
  lastSeenAt: number | null;
  /** When this browser joined through another link. */
  leftAt: number | null;
  /** When they asked for control and have not got it yet. */
  requestedAt: number | null;
}

/** One browser's participant cookie: the id of its seat. */
interface Jar {
  cookie: ID | null;
}

interface ControlRow {
  state: ControlState;
  pausedMs: number;
  /** When the current hold started, or null when the agent is not held. */
  heldSince: number | null;
  heldBefore: Checkpoint | null;
  /** The pause the current hold belongs to. */
  heldPause: ID | null;
  /** Who has control, if their seat still holds (`controllerOf`). */
  controllerId: ID | null;
  /** Writes to the run's control, interventions and control changes. The hint adds the seats that ended. */
  revision: number;
  lastPollAt: number | null;
}

export function createShareWorld(options: ShareWorldOptions): ShareWorld {
  const now = options.now ?? (() => Date.now());
  const latency = options.latency ?? (() => 150 + Math.random() * 250);
  const failing = options.failing ?? (() => false);
  const streamMode = options.streamMode ?? streamModeFromUrl;
  const { executions, traces, events } = options;
  const iso = (ms: number) => new Date(ms).toISOString();
  const move = (executionId: ID, timestamp: string | null) =>
    timestamp === null ? null : iso(Date.parse(timestamp) + options.shiftOf(executionId));

  // ── Seeds ──────────────────────────────────────────────────────────────────
  const controls = new Map<ID, ControlRow>();
  const revisions = new Map<ID, number>();
  for (const hint of [fixtures["share.hint"], ...Object.entries(fixtures).flatMap(([name, value]) =>
    name.startsWith("share.stream") ? (value as { data: Partial<StreamHint> }[]).map((frame) => frame.data) : [],
  )]) {
    if (hint.execution_id && hint.control_revision !== undefined) {
      revisions.set(hint.execution_id, Math.max(revisions.get(hint.execution_id) ?? 0, hint.control_revision));
    }
  }
  for (const seed of [fixtures["control.get"], fixtures["control.get.finished"]]) {
    const id = seed.execution_id;
    controls.set(id, {
      state: seed.state!,
      pausedMs: seed.paused_ms,
      heldSince: seed.paused_since === null ? null : Date.parse(move(id, seed.paused_since)!),
      heldBefore: seed.held_before,
      heldPause: null,
      controllerId: seed.controller?.id ?? null,
      revision: revisions.get(id) ?? 0,
      lastPollAt: seed.sdk_last_poll_at === null ? null : Date.parse(move(id, seed.sdk_last_poll_at)!),
    });
  }

  const interventions = new Map<ID, Intervention[]>();
  for (const row of [...fixtures["interventions.list"].items, ...fixtures["interventions.list.finished"].items]) {
    const id = row.execution_id;
    const moved: Intervention = {
      ...structuredClone(row),
      created_at: move(id, row.created_at)!,
      delivered_at: move(id, row.delivered_at),
      confirmed_at: move(id, row.confirmed_at),
      read_at: move(id, row.read_at),
    };
    interventions.set(id, [...(interventions.get(id) ?? []), moved].sort((a, b) => a.ordinal - b.ordinal));
  }
  const changes = new Map<ID, ControlChange[]>();
  for (const [id, seed] of [
    [fixtures["control.get"].execution_id, fixtures["control.changes"]],
    [fixtures["control.get.finished"].execution_id, fixtures["control.changes.finished"]],
  ] as const) {
    changes.set(id, seed.items.map((row) => ({ ...structuredClone(row), changed_at: move(id, row.changed_at)! })));
  }

  // The pause a seeded hold belongs to: the latest confirmed pause.
  for (const [id, control] of controls) {
    if (control.heldSince === null) continue;
    control.heldPause = [...(interventions.get(id) ?? [])].reverse().find((row) => row.action === "pause")?.id ?? null;
  }

  const tokens = new Map<ID, string>(
    [fixtures["share_links.create.controller"], fixtures["share_links.create.viewer"]].map((created) => [created.link.id, created.token]),
  );
  const links = new Map<ID, LinkRow>();
  const seats = new Map<ID, Seat>();
  for (const link of fixtures["share_links.list"].items) {
    const id = link.execution_id;
    links.set(link.id, {
      link: {
        id: link.id,
        execution_id: id,
        role: link.role,
        label: link.label,
        created_at: move(id, link.created_at)!,
        expires_at: move(id, link.expires_at)!,
        revoked_at: move(id, link.revoked_at),
      },
      token: tokens.get(link.id) ?? null,
      unnamed: link.participant_count - (link.claimed_by ? 1 : 0),
    });
    if (link.claimed_by) {
      const ref = structuredClone(link.claimed_by);
      seats.set(ref.id, { ref, linkId: link.id, requests: new Map(), lastSeenAt: null, leftAt: null, requestedAt: null });
    }
  }
  /** This browser starts with the fixture session's seat. */
  const first: Jar = { cookie: seats.has(fixtures["share.session"].participant.id) ? fixtures["share.session"].participant.id : null };

  // ── Derived views ──────────────────────────────────────────────────────────
  const execution = (id: ID) => executions.find((e) => e.id === id);
  const isTerminal = (id: ID) => execution(id)?.status !== "running";
  const isActive = (row: LinkRow) => row.link.revoked_at === null && Date.parse(row.link.expires_at) > now();
  const seatsOf = (linkId: ID) => [...seats.values()].filter((seat) => seat.linkId === linkId);
  const rowsOf = (id: ID) => interventions.get(id) ?? [];
  const lastSeq = (id: ID) => events.get(id)?.items.at(-1)?.seq ?? 0;
  const lastOrdinal = (id: ID) => rowsOf(id).at(-1)?.ordinal ?? 0;

  const buildLink = (row: LinkRow): ShareLink => ({
    ...row.link,
    claimed_by: row.link.role === "controller" ? (seatsOf(row.link.id)[0]?.ref ?? null) : null,
    participant_count: row.unnamed + seatsOf(row.link.id).length,
  });

  /** Can still have control or wait for it (backend control.py `still_seated`): the link holds and the browser has not moved on. */
  const stillSeated = (seat: Seat) => isActive(links.get(seat.linkId)!) && seat.leftAt === null;

  /** Who has control. They may be away: that alone does not end it. After the run has ended: whoever had it last. */
  function controllerSeat(id: ID): Seat | null {
    const controllerId = controls.get(id)?.controllerId;
    const seat = controllerId ? seats.get(controllerId) : undefined;
    return seat && stillSeated(seat) ? seat : null;
  }
  const controllerOf = (id: ID): ParticipantRef | null => controllerSeat(id)?.ref ?? null;

  /** Who is waiting for control, in the order they asked; nobody once the run has ended. */
  function requestsOf(id: ID): ControlRequest[] {
    if (isTerminal(id)) return [];
    return [...seats.values()]
      .filter((seat) => seat.requestedAt !== null && links.get(seat.linkId)!.link.execution_id === id && stillSeated(seat))
      .sort((a, b) => a.requestedAt! - b.requestedAt! || a.ref.id.localeCompare(b.ref.id))
      .map((seat) => ({ participant: seat.ref, requested_at: iso(seat.requestedAt!) }));
  }
  const changesOf = (id: ID) => changes.get(id) ?? [];

  function controlOf(id: ID): RunControl {
    const control = controls.get(id);
    if (!control) {
      return { ...fixtures["control.get.not_controllable"], execution_id: id };
    }
    // Only while paused: after a resume is sent the agent may still be held, but the contract no
    // longer reports it (backend control.py, `held`). Ended runs report no hold at all.
    const held = !isTerminal(id) && control.state === "paused" && control.heldSince !== null;
    return {
      execution_id: id,
      controllable: true,
      state: control.state,
      paused_ms: control.pausedMs,
      paused_since: held ? iso(control.heldSince!) : null,
      held_before: held ? control.heldBefore : null,
      sdk_last_poll_at: control.lastPollAt === null ? null : iso(control.lastPollAt),
      controller: controllerOf(id),
      control_requests: requestsOf(id),
      last_intervention_ordinal: lastOrdinal(id),
    };
  }

  /** For the controller: until others may take control. 0 once they are away or have left. */
  function hereForAnotherMs(seat: Seat, at: number): number {
    if (seat.leftAt !== null || seat.lastSeenAt === null) return 0;
    return Math.max(HERE_FOR_MS - (at - seat.lastSeenAt), 0);
  }

  /**
   * Who is on the run (backend presence.py): seated on an active link, not left for another one, and
   * seen within HERE_FOR_MS, in the order they joined. Nothing here moves control_revision.
   */
  function presenceOf(id: ID, at: number = now()): Presence {
    const people = [...seats.values()]
      .filter((seat) => {
        const row = links.get(seat.linkId)!;
        const active = row.link.revoked_at === null && Date.parse(row.link.expires_at) > at;
        const seen = seat.lastSeenAt !== null && seat.lastSeenAt > at - HERE_FOR_MS;
        return row.link.execution_id === id && active && seat.leftAt === null && seen;
      })
      .map((seat) => seat.ref);
    const controller = isTerminal(id) ? null : controllerOf(id);
    const seat = controller ? seats.get(controller.id) : undefined;
    return { execution_id: id, people, lease_remaining_ms: seat ? hereForAnotherMs(seat, at) : null };
  }

  /**
   * Somebody loses control, or stops waiting for it, when their link ends or their browser takes a seat on
   * another one, without a write. So, as the backend does (live.py `get_hint`), the hint counts the seats
   * on controller links that ended. That count never goes down.
   */
  const controllerChanges = (id: ID) =>
    [...seats.values()].filter((seat) => {
      const row = links.get(seat.linkId)!;
      return row.link.execution_id === id && row.link.role === "controller" && !stillSeated(seat);
    }).length;

  const hintOf = (id: ID): StreamHint => ({
    execution_id: id,
    execution_status: execution(id)!.status,
    last_seq: lastSeq(id),
    last_intervention_ordinal: lastOrdinal(id),
    control_revision: (controls.get(id)?.revision ?? 0) + controllerChanges(id),
    control_state: controls.get(id)?.state ?? null,
  });

  // The fixtures' revisions already include the seeded seats that ended.
  for (const [id, control] of controls) control.revision -= controllerChanges(id);

  // ── Change notification ───────────────────────────────────────────────────
  const listeners = new Set<() => void>();
  const notify = () => {
    for (const listener of listeners) listener();
  };
  const bump = (id: ID) => {
    const control = controls.get(id);
    if (control) control.revision += 1;
  };

  /** Somebody got control, or gave it up (`controller` null). Written as a row, as handover.py `_change`. */
  function changeControl(id: ID, reason: ControlChangeReason, controller: Seat | null, previous: ParticipantRef | null) {
    const rows = changesOf(id);
    changes.set(id, [
      ...rows,
      { ordinal: rows.length + 1, changed_at: iso(now()), reason, controller: controller?.ref ?? null, previous_controller: previous },
    ]);
    controls.get(id)!.controllerId = controller?.ref.id ?? null;
    bump(id);
    notify();
  }
  function giveControl(id: ID, to: Seat, reason: ControlChangeReason, previous: ParticipantRef | null) {
    to.requestedAt = null;
    changeControl(id, reason, to, previous);
  }

  // ── The simulated SDK ─────────────────────────────────────────────────────
  function append(id: ID, type: EventType, payload: StoredEvent["payload"]): StoredEvent {
    const page = events.get(id) ?? { items: [], total: 0, limit: 50, offset: 0 };
    events.set(id, page);
    const at = iso(now());
    const event: StoredEvent = { id: newId("evt"), seq: lastSeq(id) + 1, type, timestamp: at, received_at: at, payload };
    page.items.push(event);
    page.total = page.items.length;
    bump(id);
    return event;
  }

  function confirm(row: Intervention, event: StoredEvent) {
    if (row.confirmed_at !== null) return;
    row.confirmed_at = event.received_at;
    row.confirmed_by_seq = event.seq;
    if (UNCONFIRMED.has(row.status)) row.status = "confirmed";
  }

  /** Take the state an event about `row` reports, unless a pause or resume was asked for since (control.py `_follow`). */
  const follow = (control: ControlRow, row: Intervention, state: ControlState) => {
    const newer = rowsOf(row.execution_id).some((other) => other.action !== "instruct" && other.ordinal > row.ordinal);
    if (!newer) control.state = state;
  };
  const endHold = (control: ControlRow, pausedMs: number) => {
    control.heldSince = null;
    control.heldBefore = null;
    control.heldPause = null;
    control.pausedMs += pausedMs;
  };

  /** Where the agent holds: before its current step, or its last one. */
  function checkpoint(id: ID): Checkpoint {
    const steps = traces.get(id)?.steps ?? [];
    const step = [...steps].reverse().find((s) => s.status === "running") ?? steps.at(-1);
    return step ? { step_type: step.type, name: step.name } : { step_type: "custom", name: "checkpoint" };
  }

  /** One poll and one checkpoint of the simulated SDK. */
  function tick(id: ID) {
    const control = controls.get(id);
    if (!control || isTerminal(id)) return;
    const rows = rowsOf(id);
    const seqBefore = lastSeq(id);
    const revisionBefore = control.revision;
    control.lastPollAt = now();

    // Apply what an earlier poll delivered.
    for (const row of rows) {
      if (row.status !== "delivered" || row.confirmed_at !== null) continue;
      if (row.action === "pause") {
        // A later resume overtook it; that resume cancels it when it is applied.
        if (rows.some((r) => r.action === "resume" && r.ordinal > row.ordinal && UNCONFIRMED.has(r.status))) continue;
        const before = checkpoint(id);
        confirm(row, append(id, "control.paused", { intervention_id: row.id, before: { ...before } }));
        control.heldSince = now();
        control.heldBefore = before;
        control.heldPause = row.id;
        follow(control, row, "paused");
      } else if (row.action === "resume") {
        const pausedMs = control.heldSince === null ? 0 : now() - control.heldSince;
        confirm(row, append(id, "control.resumed", { intervention_id: row.id, paused_ms: pausedMs }));
        endHold(control, pausedMs);
        follow(control, row, "running");
        for (const pause of rows) {
          if (pause.action === "pause" && pause.ordinal < row.ordinal && UNCONFIRMED.has(pause.status)) pause.status = "cancelled";
        }
      } else {
        confirm(row, append(id, "control.instruction_received", { intervention_id: row.id }));
      }
    }

    // An agent that is not held reads instructions it received before this checkpoint.
    const unread = rows.filter(
      (row) => row.action === "instruct" && row.read_at === null && row.confirmed_by_seq !== null && row.confirmed_by_seq <= seqBefore,
    );
    if (unread.length && control.heldSince === null) {
      const event = append(id, "control.instruction_read", { intervention_ids: unread.map((row) => row.id) });
      for (const row of unread) {
        row.read_at = event.received_at;
        row.read_by_seq = event.seq;
      }
    }

    if (control.heldSince !== null && now() - control.heldSince >= MAX_PAUSE_MS) {
      const pausedMs = now() - control.heldSince;
      const pause = rows.find((row) => row.id === control.heldPause)!;
      append(id, "control.pause_expired", { intervention_id: control.heldPause, reason: "max_pause", paused_ms: pausedMs });
      endHold(control, pausedMs);
      follow(control, pause, "pause_expired");
    }

    // Poll: what is new is delivered now and applied at the next checkpoint.
    const fresh = rows.filter((row) => row.delivered_at === null);
    for (const row of fresh) {
      row.delivered_at = iso(now());
      if (row.status === "sent") row.status = "delivered";
    }
    if (fresh.length) bump(id);

    if (control.revision !== revisionBefore) notify();
  }

  let active = false;
  /** Starts the simulated SDK of every running controllable run, once. */
  function activate() {
    if (active) return;
    active = true;
    for (const id of controls.keys()) {
      const loop = () => {
        if (isTerminal(id)) return;
        tick(id);
        setTimeout(loop, SDK_POLL_MS);
      };
      setTimeout(loop, SDK_POLL_MS);
    }
  }

  // ── Dashboard side (§14) ──────────────────────────────────────────────────
  const linksOf = (id: ID) =>
    [...links.values()].filter((row) => row.link.execution_id === id).sort((a, b) => b.link.created_at.localeCompare(a.link.created_at));

  const dashboard: ShareWorldDashboard = {
    createLink(id, body) {
      activate();
      if (body.label && UNREADABLE.test(body.label)) invalid("label", `A label ${CANT_CONTAIN}`);
      if (!SHARE_ROLES.includes(body.role)) invalid("role", `Input should be one of ${SHARE_ROLES.join(", ")}.`);
      const expiresIn = body.expires_in_ms ?? DAY_MS;
      if (!Number.isInteger(expiresIn) || expiresIn < 1 || expiresIn > 7 * DAY_MS) {
        invalid("expires_in_ms", "Input should be a whole number of milliseconds from 1 to 7 days.");
      }
      if (body.role === "controller") {
        if (!controls.has(id)) fail("run_not_controllable", `Execution ${id} was not started with controllable: true.`);
        const status = execution(id)!.status;
        if (status !== "running") fail("execution_already_terminal", `Execution ${id} is already ${status}.`, { execution_status: status });
      }
      const token = newToken();
      const row: LinkRow = {
        link: {
          id: newId("shr"),
          execution_id: id,
          role: body.role,
          label: body.label ?? null,
          created_at: iso(now()),
          expires_at: iso(now() + expiresIn),
          revoked_at: null,
        },
        token,
        unnamed: 0,
      };
      links.set(row.link.id, row);
      // The mock knows no public origin, as a backend without SHARE_PUBLIC_ORIGIN.
      return { link: buildLink(row), token, join_path: `/live#t=${token}`, join_url: null };
    },

    listLinks: (id, params) => paginate(linksOf(id).map(buildLink), params),

    revokeLink(id, linkId) {
      activate();
      const row = links.get(linkId);
      if (!row || row.link.execution_id !== id) return fail("not_found", `Share link ${linkId} does not exist.`);
      if (row.link.revoked_at === null) {
        row.link.revoked_at = iso(now()); // counted by the hint, so no bump here
        notify();
      }
      return buildLink(row);
    },

    control: (id) => {
      activate();
      return controlOf(id);
    },

    interventions: (id, params) => {
      activate();
      return paginate(rowsOf(id), params);
    },

    controlChanges: (id, params) => {
      activate();
      return paginate(changesOf(id), params);
    },

    presence: (id) => {
      activate();
      return presenceOf(id);
    },
  };

  // ── Share side (§13) ──────────────────────────────────────────────────────
  async function respond<T>(produce: () => T): Promise<T> {
    activate();
    await new Promise((resolve) => setTimeout(resolve, latency()));
    if (failing()) fail("internal_error", fixtures["error.internal_error"].error.message);
    return structuredClone(produce());
  }

  /** The browser's seat, if its cookie names one whose link is still active. */
  function currentSeat(jar: Jar): Seat | null {
    const seat = jar.cookie === null ? undefined : seats.get(jar.cookie);
    const row = seat && links.get(seat.linkId);
    return seat && row && isActive(row) ? seat : null;
  }

  const seatOrFail = (jar: Jar): Seat =>
    currentSeat(jar) ?? fail("unauthorized", "Join with a share link first, or ask for a new one if yours has ended.");

  /** Every POST says that this person is here, also one that is then refused (backend `_present_seat`). */
  function presentSeatOrFail(jar: Jar): Seat {
    const seat = seatOrFail(jar);
    seat.lastSeenAt = now();
    return seat;
  }

  const executionOf = (seat: Seat) => links.get(seat.linkId)!.link.execution_id;

  const sessionOf = (seat: Seat): ShareSession => {
    const row = links.get(seat.linkId)!;
    return {
      participant: seat.ref,
      execution_id: row.link.execution_id,
      agent_name: execution(row.link.execution_id)!.agent_name,
      link_expires_at: row.link.expires_at,
    };
  };

  /** Only the person with control may act (backend control.py `require_control`). */
  function requireControl(id: ID, seat: Seat) {
    const controller = controllerOf(id);
    if (controller?.id !== seat.ref.id) {
      fail("not_in_control", `You don't have control of this run. ${controller ? "Somebody else" : "Nobody"} has.`, { controller: controller as Json | null });
    }
  }

  /** The run of somebody who may control it, once it is clear that it still runs (handover.py `_lock`). */
  function controllableRunOf(seat: Seat): ID {
    if (seat.ref.role !== "controller") fail("forbidden", "A viewer link does not give the right to control the run.");
    const id = executionOf(seat);
    const status = execution(id)!.status;
    if (status !== "running") fail("execution_already_terminal", `Execution ${id} is already ${status}.`, { execution_status: status });
    if (!controls.has(id)) fail("run_not_controllable", `Execution ${id} was not started with controllable: true.`);
    return id;
  }

  /** Takes control if nobody has it or whoever has it is away. Otherwise asks for it (handover.py `request_control`). */
  function requestControl(jar: Jar): RunControl {
    const seat = presentSeatOrFail(jar);
    const id = controllableRunOf(seat);
    if (!stillSeated(seat)) fail("conflict", "Your link has ended, or this browser has joined through another link since.");
    const current = controllerSeat(id);
    if (current === null || (current !== seat && hereForAnotherMs(current, now()) === 0)) {
      giveControl(id, seat, "taken", current?.ref ?? null);
    } else if (current !== seat && seat.requestedAt === null) {
      seat.requestedAt = now();
      bump(id);
      notify();
    }
    return controlOf(id);
  }

  /** Gives control to somebody who may have it, whether they asked or not (handover.py `hand_off`). */
  function handOff(jar: Jar, participantId: unknown): RunControl {
    const seat = presentSeatOrFail(jar);
    if (typeof participantId !== "string") invalid("participant_id", "Input should be a valid string.");
    const id = controllableRunOf(seat);
    requireControl(id, seat);
    const to = seats.get(participantId as ID);
    if (!to || links.get(to.linkId)!.link.execution_id !== id) fail("not_found", `Participant ${String(participantId)} does not exist.`);
    if (to !== seat) {
      if (!stillSeated(to!) || to!.ref.role !== "controller") {
        fail(
          "conflict",
          "They can't have control: they joined with a viewer link, their link has ended, or their browser has joined through another link since.",
        );
      }
      giveControl(id, to!, "handed_off", seat.ref);
    }
    return controlOf(id);
  }

  /** Gives control up without naming anybody; whoever is waiting has to ask again (handover.py `release`). */
  function releaseControl(jar: Jar): RunControl {
    const seat = presentSeatOrFail(jar);
    const id = controllableRunOf(seat);
    requireControl(id, seat);
    changeControl(id, "released", null, seat.ref);
    return controlOf(id);
  }

  function createIntervention(jar: Jar, body: InterventionCreateBody): Intervention {
    const seat = presentSeatOrFail(jar);
    if (!INTERVENTION_ACTIONS.includes(body.action)) invalid("action", `Input should be one of ${INTERVENTION_ACTIONS.join(", ")}.`);
    if (typeof body.client_request_id !== "string" || body.client_request_id.length < 1 || body.client_request_id.length > 100) {
      invalid("client_request_id", "String should have 1–100 characters.");
    }
    const text = body.text ?? null;
    if (body.action === "instruct" && (typeof text !== "string" || text.trim().length < 1 || text.length > 2000)) {
      invalid("text", "text is required for instruct, at most 2000 characters.");
    }
    if (body.action !== "instruct" && text !== null) invalid("text", `text must be null for ${body.action}`);
    if (seat.ref.role !== "controller") fail("forbidden", fixtures["error.forbidden"].error.message);

    const repeated = seat.requests.get(body.client_request_id);
    if (repeated) return repeated;

    const id = executionOf(seat);
    const control = controls.get(id) ?? fail("run_not_controllable", `Execution ${id} was not started with controllable: true.`);
    const status = execution(id)!.status;
    if (status !== "running") fail("execution_already_terminal", `Execution ${id} is already ${status}.`, { execution_status: status });
    requireControl(id, seat);
    const before = control.state;
    const allowed = ALLOWED_FROM[body.action];
    if (allowed && !allowed.includes(before)) {
      fail("invalid_control_transition", `Cannot ${body.action} a run whose control state is ${before}.`, { control_state: before });
    }
    control.state = REQUESTED_STATE[body.action] ?? before;
    control.revision += 1;
    const row: Intervention = {
      id: newId("ivn"),
      execution_id: id,
      ordinal: lastOrdinal(id) + 1,
      action: body.action,
      text,
      actor: seat.ref,
      created_at: iso(now()),
      control_state_before: before,
      control_state_after: control.state,
      status: "sent",
      delivered_at: null,
      confirmed_at: null,
      confirmed_by_seq: null,
      read_at: null,
      read_by_seq: null,
    };
    interventions.set(id, [...rowsOf(id), row]);
    seat.requests.set(body.client_request_id, row);
    notify();
    return row;
  }

  function join(jar: Jar, token: string, displayName: unknown): ShareSession {
    const row = [...links.values()].find((candidate) => candidate.token !== null && candidate.token === token);
    if (!row || !isActive(row)) return fail("unauthorized", "This share link is missing, invalid, expired or revoked.");
    const name = typeof displayName === "string" ? displayName.trim() : "";
    if (name.length < 1 || name.length > 40) invalid("display_name", "String should have 1–40 characters after trimming.");
    if (UNREADABLE.test(name)) invalid("display_name", `A name ${CANT_CONTAIN}`);

    const mine = jar.cookie === null ? undefined : seats.get(jar.cookie);
    if (mine && mine.leftAt === null && mine.linkId === row.link.id) {
      mine.lastSeenAt = now();
      return sessionOf(mine); // a rejoin keeps the first name, and changes nothing else: not even control
    }
    const seat: Seat = {
      ref: { id: newId("ptc"), display_name: name, name_verified: false, role: row.link.role },
      linkId: row.link.id,
      requests: new Map(),
      lastSeenAt: now(),
      leftAt: null,
      requestedAt: null,
    };
    if (mine && mine.leftAt === null) {
      mine.leftAt = now(); // the seat it had is gone at once, with any control or request on it
      if (mine.ref.role === "controller") notify(); // the hint counts the seat that ended
    }
    seats.set(seat.ref.id, seat);
    jar.cookie = seat.ref.id; // one seat per browser: the previous one is left behind
    // Whoever takes a new seat on a controller link while nobody has control gets it (handover.py `take_if_free`).
    const id = row.link.execution_id;
    if (row.link.role === "controller" && !isTerminal(id) && controls.has(id) && controllerSeat(id) === null) {
      giveControl(id, seat, "joined", null);
    }
    return sessionOf(seat);
  }

  function openStream(jar: Jar, handlers: ShareStreamHandlers): ShareStream {
    activate();
    let closed = false;
    const timers = new Set<ReturnType<typeof setTimeout>>();
    const later = (fn: () => void, ms: number) => {
      const timer = setTimeout(() => {
        timers.delete(timer);
        if (!closed) fn();
      }, ms);
      timers.add(timer);
      return timer;
    };
    let done = false;
    let lastSent = "";
    let ping: ReturnType<typeof setTimeout> | undefined;
    let flushing = false;

    const stop = () => {
      done = true;
      listeners.delete(onChange);
      for (const timer of timers) clearTimeout(timer);
      timers.clear();
    };
    const send = (message: StreamMessage) => {
      if (done) return;
      handlers.onMessage(structuredClone(message));
      lastSent = message.event === "revoked" ? lastSent : JSON.stringify(message.data);
      if (message.event === "end" || message.event === "revoked") {
        stop();
        return;
      }
      if (ping !== undefined) clearTimeout(ping);
      if (streamMode() !== "silent") ping = later(() => emit("ping"), PING_MS);
    };

    // The stream belongs to the seat it was opened with, even if this browser joins another link later.
    const seat = currentSeat(jar);

    /** Sends what the current state calls for: `revoked`, `end`, or the given event with the hint. */
    function emit(event: "hello" | "changed" | "ping") {
      if (!seat || !isActive(links.get(seat.linkId)!)) return send({ event: "revoked", data: {} });
      const id = executionOf(seat);
      const hint = hintOf(id);
      if (isTerminal(id)) return send({ event: "end", data: hint });
      if (event === "changed" && JSON.stringify(hint) === lastSent) return;
      send({ event, data: hint });
    }

    function onChange() {
      if (flushing || done) return;
      flushing = true;
      later(() => {
        flushing = false;
        emit("changed");
      }, COALESCE_MS);
    }

    const mode = streamMode();
    later(() => {
      if (mode === "fail" || !seat || failing()) {
        handlers.onError?.(); // EventSource never sees why: the page asks /share/session
        return;
      }
      emit("hello");
      if (!done && mode === "normal") listeners.add(onChange);
    }, latency());

    return {
      close() {
        closed = true;
        stop();
      },
    };
  }

  const browserApi = (jar: Jar): ShareApi => ({
    join: (token, body) => respond(() => join(jar, token, body?.display_name)),
    session: () => respond(() => sessionOf(seatOrFail(jar))),
    trace: () =>
      respond(() => {
        const id = executionOf(seatOrFail(jar));
        const trace = traces.get(id) ?? fail("not_found", `Execution ${id} does not exist.`);
        return cardsAsked() ? withTitledSteps(trace) : trace;
      }),
    events: (params = {}) =>
      respond(() => {
        const items = events.get(executionOf(seatOrFail(jar)))?.items ?? [];
        const after = params.after_seq;
        return paginate(after === undefined ? items : items.filter((event) => event.seq > after), params);
      }),
    control: () => respond(() => controlOf(executionOf(seatOrFail(jar)))),
    interventions: (params) => respond(() => paginate(rowsOf(executionOf(seatOrFail(jar))), params)),
    createIntervention: (body) => respond(() => createIntervention(jar, body)),
    controlChanges: (params) => respond(() => paginate(changesOf(executionOf(seatOrFail(jar))), params)),
    requestControl: () => respond(() => requestControl(jar)),
    handOff: (participantId) => respond(() => handOff(jar, participantId)),
    releaseControl: () => respond(() => releaseControl(jar)),
    heartbeat: () =>
      respond(() => {
        const seat = presentSeatOrFail(jar);
        // As of the heartbeat itself, so that the controller's own one shows a full lease.
        return presenceOf(executionOf(seat), seat.lastSeenAt!);
      }),
    hint: () => respond(() => hintOf(executionOf(seatOrFail(jar)))),
    openStream: (handlers) => openStream(jar, handlers),
  });

  return { dashboard, share: browserApi(first), browser: () => browserApi({ cookie: null }) };
}
