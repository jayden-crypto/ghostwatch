import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fixtures } from "@/mocks/fixtures";

import { ApiError } from "./errors";
import { createMockWorld, type MockState } from "./mock";
import { COALESCE_MS, HERE_FOR_MS, MAX_PAUSE_MS, PING_MS, SDK_POLL_MS, type StreamMode } from "./mock-share";
import type { StreamMessage } from "./types";

const RUNNING = fixtures["control.get"].execution_id; // controllable, running, a pause requested
const FINISHED = fixtures["control.get.finished"].execution_id; // controllable, completed
const ORDINARY = fixtures["control.get.not_controllable"].execution_id;
const CONTROLLER_TOKEN = fixtures["share_links.create.controller"].token;
const VIEWER_TOKEN = fixtures["share_links.create.viewer"].token;
const DANA = fixtures["share.session"].participant;

/** A mock world with no latency. Time is vitest's fake clock. */
function setup(options: { state?: MockState; stream?: StreamMode } = {}) {
  const { api, share } = createMockWorld({
    latency: () => 0,
    state: () => options.state ?? null,
    streamMode: () => options.stream ?? "normal",
  });
  return { api, share };
}

/** Lets the request's zero-latency timer fire, then gives its outcome. */
async function settle<T>(promise: Promise<T>): Promise<{ value?: T; error?: ApiError }> {
  const outcome = promise.then(
    (value) => ({ value }),
    (error: unknown) => {
      if (error instanceof ApiError) return { error };
      throw error;
    },
  );
  await vi.advanceTimersByTimeAsync(0);
  return outcome;
}
const ok = async <T>(promise: Promise<T>): Promise<T> => {
  const { value, error } = await settle(promise);
  if (error) throw error;
  return value as T;
};
const failure = async (promise: Promise<unknown>): Promise<ApiError> => {
  const { error } = await settle(promise);
  if (!error) throw new Error("expected the request to fail");
  return error;
};

/** Time passes for the simulated SDK and the streams. */
const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

const ticket = (() => {
  let n = 0;
  return () => `req-${++n}`;
})();

function listen(share: ReturnType<typeof setup>["share"]) {
  const messages: StreamMessage[] = [];
  let errors = 0;
  const stream = share.openStream({ onMessage: (m) => messages.push(m), onError: () => (errors += 1) });
  return { messages, stream, errors: () => errors };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-25T12:00:00Z"));
});
afterEach(() => {
  vi.useRealTimers();
});

describe("seeds", () => {
  it("starts with the fixture session, and its links have not expired", async () => {
    const { api, share } = setup();
    const session = await ok(share.session());
    expect(session).toMatchObject({ participant: DANA, execution_id: RUNNING });
    expect(Date.parse(session.link_expires_at)).toBeGreaterThan(Date.now());
    const links = await ok(api.listShareLinks(RUNNING));
    expect(links.total).toBe(fixtures["share_links.list"].total);
    for (const link of links.items) expect(Date.parse(link.expires_at)).toBeGreaterThan(Date.now());
  });

  it("answers control for ordinary runs as not controllable", async () => {
    const { api } = setup();
    expect(await ok(api.getControl(ORDINARY))).toMatchObject({ controllable: false, state: null, controller: null });
    expect((await ok(api.listInterventions(ORDINARY))).total).toBe(0);
    expect((await failure(api.getControl("exe_missing"))).code).toBe("not_found");
  });
});

describe("the simulated SDK", () => {
  it("delivers a request, then confirms it with a control event in the run's own log", async () => {
    const { api, share } = setup();
    expect((await ok(share.control())).state).toBe("pause_requested");
    // The seeded pause was delivered before the page loaded, so the next checkpoint applies it.
    const pending = (await ok(share.interventions())).items.find((row) => row.action === "pause")!;
    expect(pending.status).toBe("delivered");

    await wait(SDK_POLL_MS);
    const confirmed = (await ok(share.interventions())).items.find((row) => row.id === pending.id)!;
    expect(confirmed.status).toBe("confirmed");
    const events = await ok(api.listEvents(RUNNING, { limit: 200 }));
    const paused = events.items.find((event) => event.seq === confirmed.confirmed_by_seq)!;
    expect(paused).toMatchObject({ type: "control.paused", payload: { intervention_id: pending.id } });

    const control = await ok(share.control());
    expect(control).toMatchObject({ state: "paused", held_before: paused.payload.before });
    expect(control.paused_since).not.toBeNull();
    expect((await ok(share.hint())).last_seq).toBe(events.items.at(-1)!.seq);

    // A new request is delivered at the next poll and applied at the checkpoint after it.
    const instruction = await ok(share.createIntervention({ action: "instruct", text: "Check the order.", client_request_id: ticket() }));
    expect(instruction.status).toBe("sent");
    await wait(SDK_POLL_MS);
    expect((await ok(api.listInterventions(RUNNING))).items.find((row) => row.id === instruction.id)!.status).toBe("delivered");
    await wait(SDK_POLL_MS);
    expect((await ok(api.listInterventions(RUNNING))).items.find((row) => row.id === instruction.id)!.status).toBe("confirmed");
  });

  it("does nothing until the share or control endpoints are called", async () => {
    const { api } = setup();
    await wait(10 * SDK_POLL_MS);
    const before = (await ok(api.listEvents(RUNNING, { limit: 200 }))).total;
    expect(before).toBe(fixtures["share.hint"].last_seq);
    await ok(api.getControl(RUNNING));
    await wait(SDK_POLL_MS);
    expect((await ok(api.listEvents(RUNNING, { limit: 200 }))).total).toBeGreaterThan(before);
  });

  it("resumes, counts the hold and reads an instruction only once the agent moves", async () => {
    const { share } = setup();
    await wait(2 * SDK_POLL_MS); // the seeded pause takes effect
    const instruction = await ok(share.createIntervention({ action: "instruct", text: "Escalate refunds.", client_request_id: ticket() }));
    await wait(2 * SDK_POLL_MS);
    let row = (await ok(share.interventions())).items.find((r) => r.id === instruction.id)!;
    expect(row.status).toBe("confirmed");
    await wait(3 * SDK_POLL_MS);
    expect((await ok(share.interventions())).items.find((r) => r.id === instruction.id)!.read_at).toBeNull(); // still held

    const resume = await ok(share.createIntervention({ action: "resume", client_request_id: ticket() }));
    expect(resume).toMatchObject({ control_state_before: "paused", control_state_after: "resume_requested" });
    await wait(2 * SDK_POLL_MS);
    const control = await ok(share.control());
    expect(control).toMatchObject({ state: "running", paused_since: null, held_before: null });
    expect(control.paused_ms).toBeGreaterThanOrEqual(5 * SDK_POLL_MS);
    await wait(SDK_POLL_MS);
    row = (await ok(share.interventions())).items.find((r) => r.id === instruction.id)!;
    expect(row.read_at).not.toBeNull();
    expect(row.read_by_seq).toBeGreaterThan(row.confirmed_by_seq!);
  });

  it("stops reporting the hold once a resume is sent, while the agent is still held", async () => {
    const { share } = setup();
    await ok(share.control());
    await wait(SDK_POLL_MS); // the seeded pause takes effect
    const paused = await ok(share.control());
    expect(paused.state).toBe("paused");
    expect(paused.held_before).not.toBeNull();
    await ok(share.createIntervention({ action: "resume", client_request_id: ticket() }));
    expect(await ok(share.control())).toMatchObject({ state: "resume_requested", paused_since: null, held_before: null });
  });

  it("cancels a pause that a resume overtook", async () => {
    const { share } = setup();
    // The resume comes before the checkpoint that would apply the seeded pause.
    const resume = await ok(share.createIntervention({ action: "resume", client_request_id: ticket() }));
    expect(resume.control_state_before).toBe("pause_requested");
    await wait(2 * SDK_POLL_MS);
    const rows = (await ok(share.interventions())).items;
    expect(rows.find((r) => r.action === "pause")!.status).toBe("cancelled");
    expect(rows.find((r) => r.id === resume.id)!.status).toBe("confirmed");
    expect(await ok(share.control())).toMatchObject({ state: "running", paused_ms: 0 });
  });

  it("ends a hold that nobody resumes", async () => {
    const { share } = setup();
    await ok(share.control());
    await wait(2 * SDK_POLL_MS + MAX_PAUSE_MS + SDK_POLL_MS);
    expect((await ok(share.control())).state).toBe("pause_expired");
    const expired = (await ok(share.events({ limit: 200 }))).items.find((event) => event.type === "control.pause_expired")!;
    expect(expired.payload).toMatchObject({ reason: "max_pause" });
  });
});

describe("share requests", () => {
  it("checks credentials first, then the name", async () => {
    const { share } = setup();
    expect((await failure(share.join("gws_nope", { display_name: "" }))).code).toBe("unauthorized");
    expect(await failure(share.join(VIEWER_TOKEN, { display_name: "   " }))).toMatchObject({ code: "validation_error", status: 422 });
  });

  it("rejoins under the first name, and lets a viewer watch but not act", async () => {
    const { share } = setup();
    expect((await ok(share.join(CONTROLLER_TOKEN, { display_name: "Someone else" }))).participant).toEqual(DANA);
    const viewer = await ok(share.join(VIEWER_TOKEN, { display_name: "  Sam  " }));
    expect(viewer.participant).toMatchObject({ display_name: "Sam", role: "viewer", name_verified: false });
    expect((await failure(share.createIntervention({ action: "pause", client_request_id: ticket() }))).code).toBe("forbidden");
    // This browser left Dana's seat behind, and that seat still holds the controller link.
    expect((await failure(share.join(CONTROLLER_TOKEN, { display_name: "Sam" }))).code).toBe("controller_link_claimed");
  });

  it("refuses a transition the state does not allow, and repeats a request instead of doubling it", async () => {
    const { share } = setup();
    const refused = await failure(share.createIntervention({ action: "pause", client_request_id: ticket() }));
    expect(refused).toMatchObject({ code: "invalid_control_transition", details: { control_state: "pause_requested" } });
    const id = ticket();
    const first = await ok(share.createIntervention({ action: "instruct", text: "Hold refunds.", client_request_id: id }));
    const again = await ok(share.createIntervention({ action: "instruct", text: "Hold refunds.", client_request_id: id }));
    expect(again.id).toBe(first.id);
    expect((await ok(share.interventions())).items.filter((row) => row.action === "instruct" && row.text === "Hold refunds.")).toHaveLength(1);
    expect((await failure(share.createIntervention({ action: "instruct", text: "", client_request_id: ticket() }))).code).toBe("validation_error");
  });

  it("returns only later events with after_seq", async () => {
    const { share } = setup();
    const all = await ok(share.events());
    const later = await ok(share.events({ after_seq: 2 }));
    expect(later.items.every((event) => event.seq > 2)).toBe(true);
    expect(later.total).toBe(all.items.filter((event) => event.seq > 2).length);
  });

  it("fails every request in the error state", async () => {
    const { share } = setup({ state: "error" });
    expect((await failure(share.session())).code).toBe("internal_error");
  });
});

describe("presence", () => {
  it("counts the controller here from a heartbeat, for HERE_FOR_MS", async () => {
    const { api, share } = setup();
    // The seeded seat has never been seen.
    expect(await ok(api.getPresence(RUNNING))).toEqual({ execution_id: RUNNING, people: [], lease_remaining_ms: 0 });
    expect(await ok(share.heartbeat())).toEqual({ execution_id: RUNNING, people: [DANA], lease_remaining_ms: HERE_FOR_MS });
    await wait(10_000);
    expect(await ok(api.getPresence(RUNNING))).toMatchObject({ people: [DANA], lease_remaining_ms: HERE_FOR_MS - 10_000 });
    await wait(HERE_FOR_MS - 10_000);
    expect(await ok(api.getPresence(RUNNING))).toMatchObject({ people: [], lease_remaining_ms: 0 });
  });

  it("takes any POST as a sign of life, also one that is refused", async () => {
    const { api, share } = setup();
    await ok(share.heartbeat());
    await wait(25_000);
    expect((await failure(share.createIntervention({ action: "instruct", text: "", client_request_id: ticket() }))).code).toBe("validation_error");
    await wait(10_000);
    expect(await ok(api.getPresence(RUNNING))).toMatchObject({ people: [DANA], lease_remaining_ms: HERE_FOR_MS - 10_000 });
  });

  it("lists people in join order, and drops a seat at once when its browser joins another link", async () => {
    const { api, share } = setup();
    await ok(share.heartbeat());
    const sam = (await ok(share.join(VIEWER_TOKEN, { display_name: "Sam" }))).participant;
    // This browser is Sam now. Dana's seat has left, so the controller is away.
    expect(await ok(share.heartbeat())).toEqual({ execution_id: RUNNING, people: [sam], lease_remaining_ms: 0 });
    await ok(api.revokeShareLink(RUNNING, fixtures["share_links.create.viewer"].link.id));
    expect((await ok(api.getPresence(RUNNING))).people).toEqual([]);
    expect((await failure(share.heartbeat())).code).toBe("unauthorized");
  });

  it("reports no lease once the run has ended, or for a run nobody has joined", async () => {
    const { api } = setup();
    expect(await ok(api.getPresence(FINISHED))).toEqual({ execution_id: FINISHED, people: [], lease_remaining_ms: null });
    expect(await ok(api.getPresence(ORDINARY))).toEqual({ execution_id: ORDINARY, people: [], lease_remaining_ms: null });
    expect((await failure(api.getPresence("exe_missing"))).code).toBe("not_found");
  });
});

describe("share links", () => {
  it("allows one active controller link, and a new one after a revoke", async () => {
    const { api, share } = setup();
    const exists = await failure(api.createShareLink(RUNNING, { role: "controller" }));
    expect(exists).toMatchObject({ code: "controller_link_exists", details: { link_id: fixtures["share_links.create.controller"].link.id } });

    const revoked = await ok(api.revokeShareLink(RUNNING, fixtures["share_links.create.controller"].link.id));
    expect(revoked.revoked_at).not.toBeNull();
    expect((await failure(share.session())).code).toBe("unauthorized"); // Dana is cut off
    expect((await ok(api.getControl(RUNNING))).controller).toBeNull();

    const created = await ok(api.createShareLink(RUNNING, { role: "controller", label: "Pager" }));
    expect(created).toMatchObject({ join_path: `/live#t=${created.token}`, join_url: null, link: { role: "controller", label: "Pager" } });
    const joined = await ok(share.join(created.token, { display_name: "Lee" }));
    expect((await ok(api.getControl(RUNNING))).controller).toEqual(joined.participant);
  });

  it("starts with the fixture hint, and moves it when a claimed controller link expires", async () => {
    const { api, share } = setup();
    expect((await ok(share.hint())).control_revision).toBe(fixtures["share.hint"].control_revision);

    await ok(api.revokeShareLink(RUNNING, fixtures["share_links.create.controller"].link.id));
    const created = await ok(api.createShareLink(RUNNING, { role: "controller", expires_in_ms: 5_500 }));
    await ok(share.join(created.token, { display_name: "Lee" }));
    await ok(share.join(VIEWER_TOKEN, { display_name: "Sam" })); // this browser watches from here on
    expect((await ok(api.getControl(RUNNING))).controller?.display_name).toBe("Lee");

    // The simulated SDK polls on whole seconds, so nothing else changes between these two reads.
    await wait(5_400);
    const before = (await ok(share.hint())).control_revision;
    await wait(200);
    expect((await ok(api.getControl(RUNNING))).controller).toBeNull();
    const after = (await ok(share.hint())).control_revision;
    expect(after).toBe(before + 1);

    // A new controller link marks the expired one revoked; the count must not go down.
    await wait(200);
    await ok(api.createShareLink(RUNNING, { role: "controller" }));
    expect((await ok(share.hint())).control_revision).toBe(after);
  });

  it("refuses controller links on runs that cannot be controlled, but shares them for viewing", async () => {
    const { api } = setup();
    expect((await failure(api.createShareLink(ORDINARY, { role: "controller" }))).code).toBe("run_not_controllable");
    expect((await failure(api.createShareLink(FINISHED, { role: "controller" }))).code).toBe("execution_already_terminal");
    expect((await ok(api.createShareLink(FINISHED, { role: "viewer" }))).link.role).toBe("viewer");
  });
});

describe("the stream", () => {
  it("says hello, coalesces changes, and pings when nothing happens", async () => {
    const { share } = setup();
    const { messages } = listen(share);
    await wait(0);
    expect(messages.map((m) => m.event)).toEqual(["hello"]);

    // Two requests in a row: one frame.
    await ok(share.createIntervention({ action: "resume", client_request_id: ticket() }));
    await ok(share.createIntervention({ action: "instruct", text: "Wait for me.", client_request_id: ticket() }));
    await wait(COALESCE_MS);
    expect(messages.map((m) => m.event)).toEqual(["hello", "changed"]);
    const changed = messages[1];
    expect(changed.event === "changed" && changed.data.control_state).toBe("resume_requested");

    // The SDK settles everything within a few polls, then nothing changes.
    await wait(5 * SDK_POLL_MS);
    const settled = messages.length;
    await wait(PING_MS);
    expect(messages.slice(settled).map((m) => m.event)).toEqual(["ping"]);
  });

  it("is revoked with its link", async () => {
    const { api, share } = setup();
    const { messages } = listen(share);
    await wait(0);
    await ok(api.revokeShareLink(RUNNING, fixtures["share_links.create.controller"].link.id));
    await wait(COALESCE_MS);
    expect(messages.at(-1)).toEqual({ event: "revoked", data: {} });
    await wait(PING_MS);
    expect(messages.at(-1)!.event).toBe("revoked"); // nothing after it
  });

  it("ends at once for a finished run", async () => {
    const { api, share } = setup();
    const link = await ok(api.createShareLink(FINISHED, { role: "viewer" }));
    await ok(share.join(link.token, { display_name: "Ana" }));
    const { messages } = listen(share);
    await wait(0);
    expect(messages.map((m) => m.event)).toEqual(["end"]);
    expect(messages[0].event === "end" && messages[0].data.execution_status).toBe("completed");
  });

  it("can be made to fail or go silent", async () => {
    const failing = listen(setup({ stream: "fail" }).share);
    await wait(0);
    expect(failing.errors()).toBe(1);
    expect(failing.messages).toEqual([]);

    const silent = listen(setup({ stream: "silent" }).share);
    await wait(PING_MS * 3);
    expect(silent.messages.map((m) => m.event)).toEqual(["hello"]);
  });

  it("sends nothing once closed", async () => {
    const { share } = setup();
    const { messages, stream } = listen(share);
    stream.close();
    await wait(PING_MS);
    expect(messages).toEqual([]);
  });
});
