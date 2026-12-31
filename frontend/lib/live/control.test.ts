import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api/errors";
import { CONTROL_STATES, type ControlState, type RunControl, type ShareSession } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

import { allows, controllerNamed, newRequestId, refusal, stagesOf, standingOf, stateNote, unanswered } from "./control";

const SESSION: ShareSession = fixtures["share.session"];
const CONTROL: RunControl = fixtures["control.get"];

describe("allows", () => {
  // Contract §13, "Allowed transitions", one row per state.
  const table: Record<ControlState, { pause: boolean; resume: boolean }> = {
    running: { pause: true, resume: false },
    pause_requested: { pause: false, resume: true },
    paused: { pause: false, resume: true },
    resume_requested: { pause: true, resume: false },
    pause_expired: { pause: true, resume: true },
  };
  it.each(CONTROL_STATES)("follows the contract from %s", (state) => {
    expect(allows("pause", state)).toBe(table[state].pause);
    expect(allows("resume", state)).toBe(table[state].resume);
    expect(allows("instruct", state)).toBe(true);
  });
});

describe("standingOf", () => {
  it("is in control only when the controller is this participant", () => {
    expect(standingOf(SESSION, { ...CONTROL, controller: SESSION.participant })).toBe("in_control");
  });

  it("goes by participant id, not by role", () => {
    const other = { ...SESSION.participant, id: "ptc_00000000000000000000000000000009", display_name: "Sam" };
    expect(standingOf(SESSION, { ...CONTROL, controller: other })).toBe("not_in_control");
    expect(standingOf(SESSION, { ...CONTROL, controller: null })).toBe("not_in_control");
  });

  it("is a viewer with a viewer link, whoever has control", () => {
    const viewer = { ...SESSION, participant: { ...SESSION.participant, role: "viewer" as const } };
    expect(standingOf(viewer, { ...CONTROL, controller: viewer.participant })).toBe("viewer");
  });
});

describe("stateNote", () => {
  it("says a requested pause has not happened yet", () => {
    expect(stateNote({ ...CONTROL, state: "pause_requested" })).toMatch(/^Pause requested\. The agent keeps going until its next checkpoint/);
  });

  it("warns what resuming runs while paused before a step", () => {
    const paused = fixtures["control.get.paused"];
    expect(stateNote(paused)).toBe(
      "Paused right before send_digest. Resuming runs it. But if there is an instruction the agent hasn't read, a tool with side effects is cancelled instead.",
    );
    expect(stateNote({ ...paused, held_before: { step_type: "llm_call", name: "decide" } })).toBe("Paused right before decide. Resuming runs it.");
    expect(stateNote({ ...paused, held_before: null })).toBe("Paused. The agent is held at a checkpoint.");
  });

  it("explains an expired pause, and says nothing while running", () => {
    expect(stateNote({ ...CONTROL, state: "pause_expired" })).toMatch(/tools with side effects stay blocked until someone resumes/);
    expect(stateNote({ ...CONTROL, state: "running" })).toBeNull();
  });
});

describe("requests", () => {
  it("makes a fresh 32-character id each time", () => {
    const a = newRequestId();
    expect(a).toMatch(/^[0-9a-f]{32}$/);
    expect(newRequestId()).not.toBe(a);
  });

  it("treats only a missing or broken answer as one to resend", () => {
    expect(unanswered(new ApiError("network_error", "no answer"))).toBe(true);
    expect(unanswered(new ApiError("internal_error", "boom", 502))).toBe(true);
    expect(unanswered(new ApiError("invalid_response", "not JSON", 200))).toBe(true);
    expect(unanswered(new ApiError("invalid_control_transition", "moved", 409))).toBe(false);
    expect(unanswered(new ApiError("forbidden", "viewer", 403))).toBe(false);
    expect(unanswered(new Error("other"))).toBe(false);
  });

  it("explains refusals", () => {
    expect(refusal(new ApiError("not_in_control", "x", 409))).toMatch(/Someone else has control/);
    expect(refusal(new ApiError("not_in_control", "x", 409, { controller: null }))).toMatch(/Nobody has control/);
    expect(refusal(new ApiError("invalid_control_transition", "x", 409))).toMatch(/state changed before this arrived/);
    expect(refusal(new ApiError("network_error", "x"))).toMatch(/can't count twice/);
  });
});

describe("stagesOf", () => {
  it("lists sent, delivered, confirmed and read with when each was reached", () => {
    const row = fixtures["share.interventions"].items[0];
    expect(stagesOf(row).map((stage) => [stage.label, stage.at])).toEqual([
      ["Sent", row.created_at],
      ["Delivered", row.delivered_at],
      ["Confirmed", row.confirmed_at],
      ["Read", null],
    ]);
  });
});

describe("controllerNamed", () => {
  it("reads who has control from a refusal, and nothing else", () => {
    const dana = { id: "ptc_1", display_name: "Dana", role: "controller" };
    expect(controllerNamed({ controller: dana })).toEqual(dana);
    expect(controllerNamed({ controller: null })).toBeNull();
    for (const details of [null, undefined, [], {}, { controller: "Dana" }, { controller: { id: 1 } }]) expect(controllerNamed(details)).toBeUndefined();
  });
});
