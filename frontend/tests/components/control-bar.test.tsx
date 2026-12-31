import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/errors";
import type { ShareApi } from "@/lib/api/share-client";
import type { ID, Intervention, RunControl, ShareSession } from "@/lib/api/types";
import type { Silence } from "@/lib/live/agent-silence";
import { requestKey, type Lease, type Present } from "@/lib/live/handover";
import { fixtures } from "@/mocks/fixtures";

const share = {
  createIntervention: vi.fn<ShareApi["createIntervention"]>(),
  requestControl: vi.fn<ShareApi["requestControl"]>(),
  handOff: vi.fn<ShareApi["handOff"]>(),
  releaseControl: vi.fn<ShareApi["releaseControl"]>(),
};
vi.mock("@/lib/api/share-client", () => ({ shareApi: share }));
const { ControlBar } = await import("@/components/live/control-bar");

const SESSION: ShareSession = fixtures["share.session"];
const ME = SESSION.participant;
const CONTROL: RunControl = { ...fixtures["control.get"], state: "running", controller: ME };
const INSTRUCTION: Intervention = fixtures["share.interventions"].items[0];
const SAM = { ...ME, id: "ptc_00000000000000000000000000000009", display_name: "Sam" };

interface BarOptions {
  session?: ShareSession;
  control?: RunControl;
  instructions?: Intervention[];
  ended?: boolean;
  onSent?: () => void;
  onControl?: (control: RunControl) => void;
  onCheckAway?: (receivedAt: number) => void;
  instructionsError?: unknown;
  lease?: Lease | null;
  present?: Present | null;
  silence?: Silence | null;
}

function bar(options: BarOptions = {}) {
  const props = { onSent: vi.fn(), onControl: vi.fn(), onCheckAway: vi.fn(), ...options };
  const { rerender } = render(barElement(props));
  return { ...props, rerender: (more: BarOptions) => rerender(barElement({ ...props, ...more })) };
}

function barElement({
  session = SESSION,
  control = CONTROL,
  instructions = [],
  ended = false,
  onSent = () => {},
  onControl = () => {},
  onCheckAway = () => {},
  instructionsError = null,
  lease = null,
  present = null,
  silence = null,
}: BarOptions) {
  return (
    <ControlBar
      session={session}
      control={control}
      controlError={null}
      onRetryControl={() => {}}
      instructions={instructions}
      instructionsError={instructionsError}
      onRetryInstructions={() => {}}
      ended={ended}
      onSent={onSent}
      onControl={onControl}
      lease={lease}
      present={present}
      silence={silence}
      onCheckAway={onCheckAway}
    />
  );
}

/** Who is here, by an answer to a heartbeat sent after this page saw every request in `control`. */
const here = (control: RunControl, ...ids: ID[]): Present => ({
  ids: new Set(ids),
  checked: new Set(control.control_requests.map(requestKey)),
});

const button = (name: string) => screen.getByRole("button", { name });
const region = () => screen.getByRole("region", { name: "Run control" });

beforeEach(() => {
  share.createIntervention.mockReset().mockResolvedValue(fixtures["interventions.create.pause"]);
  share.requestControl.mockReset().mockResolvedValue(CONTROL);
  share.handOff.mockReset().mockResolvedValue({ ...CONTROL, controller: SAM });
  share.releaseControl.mockReset().mockResolvedValue({ ...CONTROL, controller: null });
});

describe("ControlBar", () => {
  it("lets the person in control pause a running run, not resume it", () => {
    bar();
    expect(region()).toHaveTextContent("You have control.");
    expect(button("Pause")).toBeEnabled();
    expect(button("Resume")).toBeDisabled();
  });

  it("shows a requested pause as requested, with resume allowed and pause not", () => {
    bar({ control: { ...CONTROL, state: "pause_requested" } });
    expect(within(region()).getByText("Pause requested")).toBeInTheDocument();
    expect(within(region()).queryByText("Paused")).not.toBeInTheDocument();
    expect(screen.getByTestId("control-note")).toHaveTextContent(/keeps going until its next checkpoint/);
    expect(button("Pause")).toBeDisabled();
    expect(button("Resume")).toBeEnabled();
  });

  it("warns what resuming runs while paused before a step", () => {
    bar({ control: { ...fixtures["control.get.paused"], controller: ME } });
    expect(screen.getByTestId("control-note")).toHaveTextContent("Paused right before send_digest. Resuming runs it.");
    expect(button("Resume")).toBeEnabled();
  });

  it("allows another pause and instructions while a resume is on its way", () => {
    bar({ control: { ...CONTROL, state: "resume_requested" } });
    expect(button("Pause")).toBeEnabled();
    expect(button("Resume")).toBeDisabled();
    expect(screen.getByLabelText("Instruction for the agent")).toBeEnabled();
  });

  it("shows a viewer the state and who has control, without buttons", () => {
    const viewer = { ...SESSION, participant: { ...ME, id: "ptc_00000000000000000000000000000007", role: "viewer" as const } };
    bar({ session: viewer, control: { ...CONTROL, state: "paused" } });
    expect(within(region()).getByText("Paused")).toBeInTheDocument();
    expect(region()).toHaveTextContent(`${ME.display_name} (name not verified) has control.`);
    expect(region()).toHaveTextContent(/viewer link/);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Instruction for the agent")).not.toBeInTheDocument();
  });

  it("lets someone on a controller link without control ask for it, and shows the answer", async () => {
    const { onControl } = bar({ control: { ...CONTROL, controller: SAM } });
    expect(region()).toHaveTextContent("Sam (name not verified) has control.");
    expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    await userEvent.click(button("Ask for control"));
    expect(share.requestControl).toHaveBeenCalledTimes(1);
    expect(onControl).toHaveBeenCalledWith(CONTROL);
  });

  it("says when you asked, and doesn't offer to ask again", () => {
    const control = { ...CONTROL, controller: SAM, control_requests: [{ participant: ME, requested_at: "2026-11-15T17:00:00.000Z" }] };
    bar({ control });
    expect(region()).toHaveTextContent("You asked for control. Sam (name not verified) can hand it to you.");
    expect(screen.queryByRole("button", { name: "Ask for control" })).not.toBeInTheDocument();
  });

  it("offers to take control when nobody has it", async () => {
    bar({ control: { ...CONTROL, controller: null } });
    expect(region()).toHaveTextContent("Nobody has control. You can take it.");
    await userEvent.click(button("Take control"));
    expect(share.requestControl).toHaveBeenCalledTimes(1);
  });

  it("counts down once the controller may be away, and only takes when an answer says they are", () => {
    const control = { ...CONTROL, controller: SAM };
    bar({ control, lease: { ms: 30_000, receivedAt: Date.now() } });
    expect(region()).not.toHaveTextContent(/may be away/);
    cleanup();
    bar({ control, lease: { ms: 12_000, receivedAt: Date.now() } });
    expect(region()).toHaveTextContent("Sam (name not verified) may be away. You can take control in 0:12.");
    expect(screen.queryByRole("button", { name: "Take control" })).not.toBeInTheDocument();
    cleanup();
    bar({ control, lease: { ms: 0, receivedAt: Date.now() } });
    expect(region()).toHaveTextContent("Sam (name not verified) is away. You can take control.");
    expect(button("Take control")).toBeEnabled();
  });

  it("asks for a new heartbeat when the count reaches 0, and offers nothing until it answers", () => {
    const receivedAt = Date.now() - 6_000;
    const { onCheckAway } = bar({ control: { ...CONTROL, controller: SAM }, lease: { ms: 5_000, receivedAt } });
    expect(region()).toHaveTextContent("Sam (name not verified) may be away. Checking…");
    expect(screen.queryByRole("button", { name: "Take control" })).not.toBeInTheDocument();
    expect(onCheckAway).toHaveBeenCalledWith(receivedAt);
  });

  it("hands control to somebody who asked and is here, and hides a request answered Not now", async () => {
    const lee = { ...SAM, id: "ptc_00000000000000000000000000000010", display_name: "Lee" };
    const control = {
      ...CONTROL,
      control_requests: [
        { participant: SAM, requested_at: "2026-11-15T17:00:00.000Z" },
        { participant: lee, requested_at: "2026-11-15T17:00:01.000Z" },
      ],
    };
    const { onControl } = bar({ control, present: here(control, ME.id, SAM.id) });
    const [sam, away] = screen.getAllByTestId("control-request");
    expect(away).toHaveTextContent("They aren't here right now");
    expect(within(away).queryByRole("button", { name: /Hand off/ })).not.toBeInTheDocument();
    await userEvent.click(within(away).getByRole("button", { name: "Not now" }));
    expect(screen.getAllByTestId("control-request")).toHaveLength(1);
    await userEvent.click(within(sam).getByRole("button", { name: "Hand off to Sam" }));
    expect(share.handOff).toHaveBeenCalledWith(SAM.id);
    expect(onControl).toHaveBeenCalledWith({ ...CONTROL, controller: SAM });
  });

  it("shows a request answered Not now again on Show", async () => {
    const control = { ...CONTROL, control_requests: [{ participant: SAM, requested_at: "2026-11-15T17:00:00.000Z" }] };
    bar({ control, present: here(control, ME.id, SAM.id) });
    await userEvent.click(button("Not now"));
    expect(screen.queryByTestId("control-request")).not.toBeInTheDocument();
    expect(region()).toHaveTextContent("1 request hidden.");
    await userEvent.click(button("Show"));
    expect(screen.getByTestId("control-request")).toHaveTextContent("Sam (name not verified) asked for control");
    expect(region()).not.toHaveTextContent("hidden");
    expect(button("Hand off to Sam")).toBeEnabled();
    expect(button("Hand off to Sam").querySelector("bdi")).toHaveTextContent("Sam");
  });

  it("offers the hand-off until an answer sent after the request says that person isn't here", () => {
    const control = { ...CONTROL, control_requests: [{ participant: SAM, requested_at: "2026-11-15T17:00:00.000Z" }] };
    // The last heartbeat failed: who is here isn't known.
    const { rerender } = bar({ control, present: null });
    expect(button("Hand off to Sam")).toBeEnabled();
    expect(region()).not.toHaveTextContent("aren't here");
    // Sam joined and asked after the last heartbeat was sent, so it can't say whether Sam is here.
    rerender({ present: { ids: new Set([ME.id]), checked: new Set() } });
    expect(button("Hand off to Sam")).toBeEnabled();
    expect(region()).not.toHaveTextContent("aren't here");
    rerender({ present: here(control, ME.id) });
    expect(screen.queryByRole("button", { name: "Hand off to Sam" })).not.toBeInTheDocument();
    expect(region()).toHaveTextContent("They aren't here right now");
  });

  it("announces a pause, who has control and who asks for it, but no running times", () => {
    const announced = () => screen.getAllByRole("status").map((one) => one.textContent);
    const { rerender } = bar({ control: { ...CONTROL, controller: SAM } });
    const [state] = screen.getAllByRole("status");
    expect(announced()).toEqual(["ControlRunningSam (name not verified) has control."]);

    rerender({ control: { ...CONTROL, state: "paused", paused_since: new Date().toISOString() } });
    // The same element with a new text: a screen reader only announces changes of a status that is already there.
    expect(screen.getAllByRole("status")[0]).toBe(state);
    expect(announced()).toEqual(["ControlPausedYou have control.", ""]);

    const requests = screen.getAllByRole("status")[1];
    rerender({ control: { ...CONTROL, control_requests: [{ participant: SAM, requested_at: "2026-11-15T17:00:00.000Z" }] } });
    expect(screen.getAllByRole("status")[1]).toBe(requests);
    expect(announced()).toEqual(["ControlRunningYou have control.", "Asking for control: Sam (name not verified)"]);
  });

  it("gives up control at once while running, and warns first while the run is held", async () => {
    bar();
    await userEvent.click(button("Give up control"));
    expect(share.releaseControl).toHaveBeenCalledTimes(1);
    cleanup();
    bar({ control: { ...CONTROL, state: "paused" } });
    await userEvent.click(button("Give up control"));
    expect(screen.getByRole("alert")).toHaveTextContent("nobody can resume it until somebody takes control");
    expect(share.releaseControl).toHaveBeenCalledTimes(1);
    await userEvent.click(within(screen.getByRole("alert")).getByRole("button", { name: "Give up control" }));
    expect(share.releaseControl).toHaveBeenCalledTimes(2);
  });

  it("drops the warning about a held run once the run is running again", async () => {
    const { rerender } = bar({ control: { ...CONTROL, state: "paused" } });
    await userEvent.click(button("Give up control"));
    expect(screen.getByRole("alert")).toHaveTextContent("The run is held.");
    rerender({ control: CONTROL });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await userEvent.click(button("Give up control"));
    expect(share.releaseControl).toHaveBeenCalledTimes(1);
  });

  it("shows no error when a retried release finds control already given up", async () => {
    share.releaseControl
      .mockRejectedValueOnce(new ApiError("network_error", "no answer"))
      .mockRejectedValueOnce(new ApiError("not_in_control", "nobody", 409, { controller: null }));
    const { onSent } = bar();
    await userEvent.click(button("Give up control"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Trying again is safe.");
    await userEvent.click(button("Try again"));
    await vi.waitFor(() => expect(onSent).toHaveBeenCalled());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("drops the warning about a lost answer once the run's control shows that the request went through", async () => {
    const lost = () => new ApiError("network_error", "Could not reach the share server.", null);
    share.requestControl.mockRejectedValueOnce(lost());
    const { rerender } = bar({ control: { ...CONTROL, controller: null } });
    await userEvent.click(button("Take control"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Trying again is safe.");
    rerender({ control: { ...CONTROL, controller: SAM } }); // somebody else has it: that says nothing about the request
    expect(screen.getByRole("alert")).toBeInTheDocument();
    rerender({ control: CONTROL });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    share.releaseControl.mockRejectedValueOnce(lost());
    await userEvent.click(button("Give up control"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Trying again is safe.");
    rerender({ control: { ...CONTROL, controller: null } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("says who has control when a hand-off is refused for not having it", async () => {
    share.handOff.mockRejectedValueOnce(new ApiError("not_in_control", "taken", 409, { controller: { ...SAM, display_name: "Kim" } }));
    const control = { ...CONTROL, control_requests: [{ participant: SAM, requested_at: "2026-11-15T17:00:00.000Z" }] };
    bar({ control, present: here(control, SAM.id) });
    await userEvent.click(button("Hand off to Sam"));
    expect(await screen.findByRole("alert")).toHaveTextContent("You don't have control any more: Kim (name not verified) has it.");
  });

  it("turns off once the run has ended, whatever the state says", () => {
    bar({ control: { ...CONTROL, state: "paused", paused_ms: 4_000 }, ended: true });
    expect(region()).toHaveTextContent(/The run has ended, so it can't be paused or instructed any more\. It was paused for 4\.0 ?s in all\./);
    expect(within(region()).queryByText("Paused")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("says who had control last once the run has ended, and nothing if the server names nobody", () => {
    const { rerender } = bar({ ended: true });
    expect(region()).toHaveTextContent("You had control last.");
    rerender({ control: { ...CONTROL, controller: SAM } });
    expect(region()).toHaveTextContent("Sam (name not verified) had control last.");
    rerender({ control: { ...CONTROL, controller: null } });
    expect(region()).not.toHaveTextContent(/ha[ds] control/);
  });

  it("keeps what was typed when the run ends, and doesn't say whether it was sent", async () => {
    const { rerender } = bar();
    await userEvent.type(screen.getByLabelText("Instruction for the agent"), "Escalate refunds");
    rerender({ ended: true });
    expect(screen.queryByLabelText("Instruction for the agent")).not.toBeInTheDocument();
    expect(region()).toHaveTextContent("Still in the box when the run ended:Escalate refunds");
  });

  it("shows no left-over text when the box was empty", () => {
    const { rerender } = bar();
    rerender({ ended: true });
    expect(region()).not.toHaveTextContent("Still in the box");
  });

  it("tells a screen reader that the run has ended", () => {
    const { rerender } = bar();
    const status = within(region()).getAllByRole("status").find((element) => element.textContent.includes("You have control."))!;
    rerender({ ended: true });
    expect(status).toBeInTheDocument();
    expect(status).toHaveTextContent("The run has ended");
  });

  it("keeps the keyboard in the box when the control that had focus goes away", async () => {
    const { rerender } = bar();
    await userEvent.click(screen.getByLabelText("Instruction for the agent"));
    rerender({ ended: true });
    expect(region()).toHaveFocus();
  });

  it("leaves the focus alone when it was somewhere else", async () => {
    const { rerender } = bar();
    await userEvent.click(screen.getByLabelText("Instruction for the agent"));
    await userEvent.click(document.body);
    rerender({ ended: true });
    expect(document.body).toHaveFocus();
  });

  it("shows nothing for a run that isn't controllable", () => {
    const { container } = render(
      <ControlBar
        session={SESSION}
        control={fixtures["control.get.not_controllable"]}
        controlError={null}
        onRetryControl={() => {}}
        instructions={[]}
        instructionsError={null}
        onRetryInstructions={() => {}}
        ended={false}
        onSent={() => {}}
        onControl={() => {}}
        lease={null}
        present={null}
        silence={null}
        onCheckAway={() => {}}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("sends a pause, then asks for the new state", async () => {
    const { onSent } = bar();
    await userEvent.click(button("Pause"));
    expect(share.createIntervention).toHaveBeenCalledTimes(1);
    const body = share.createIntervention.mock.calls[0][0];
    expect(body).toEqual({ action: "pause", text: null, client_request_id: expect.stringMatching(/^[0-9a-f]{32}$/) });
    expect(onSent).toHaveBeenCalled();
    // Nothing on screen claims the pause before /share/control says so.
    expect(within(region()).queryByText("Pause requested")).not.toBeInTheDocument();
  });

  it("resends a pause that got no answer with the same id, and a new click after an answer gets a new id", async () => {
    share.createIntervention.mockRejectedValueOnce(new ApiError("network_error", "no answer"));
    bar();
    await userEvent.click(button("Pause"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/may or may not have arrived/);
    await userEvent.click(button("Try again"));
    await userEvent.click(button("Pause"));
    const ids = share.createIntervention.mock.calls.map(([body]) => body.client_request_id);
    expect(ids).toHaveLength(3);
    expect(ids[1]).toBe(ids[0]);
    expect(ids[2]).not.toBe(ids[0]);
  });

  it("treats a second click after no answer as the same request", async () => {
    share.createIntervention.mockRejectedValueOnce(new ApiError("network_error", "no answer"));
    bar();
    await userEvent.click(button("Pause"));
    await screen.findByRole("alert");
    await userEvent.click(button("Pause"));
    const [first, second] = share.createIntervention.mock.calls.map(([body]) => body.client_request_id);
    expect(second).toBe(first);
  });

  it("says why a request was refused, and refetches", async () => {
    share.createIntervention.mockRejectedValueOnce(new ApiError("invalid_control_transition", "moved", 409));
    const { onSent } = bar();
    await userEvent.click(button("Pause"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/state changed before this arrived/);
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(onSent).toHaveBeenCalled();
  });

  it("sends an instruction, reusing its id only for the same text after no answer", async () => {
    share.createIntervention.mockResolvedValue(fixtures["interventions.create.instruct"]);
    share.createIntervention.mockRejectedValueOnce(new ApiError("network_error", "no answer"));
    bar();
    const box = screen.getByLabelText("Instruction for the agent");
    await userEvent.type(box, "  Escalate refunds  ");
    await userEvent.click(button("Send instruction"));
    await screen.findByRole("alert");
    await userEvent.click(button("Send instruction"));
    expect(box).toHaveValue("");
    await userEvent.type(box, "Something else");
    await userEvent.click(button("Send instruction"));
    const calls = share.createIntervention.mock.calls.map(([body]) => body);
    expect(calls[0]).toMatchObject({ action: "instruct", text: "Escalate refunds" });
    expect(calls[1].client_request_id).toBe(calls[0].client_request_id);
    expect(calls[2]).toMatchObject({ text: "Something else" });
    expect(calls[2].client_request_id).not.toBe(calls[0].client_request_id);
  });

  it("sends with Enter, once, and starts a new line with Shift and Enter", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: false }));
    let answer = () => {};
    share.createIntervention.mockImplementation(() => new Promise((resolve) => (answer = () => resolve(INSTRUCTION))));
    bar();
    const box = screen.getByLabelText("Instruction for the agent");
    await userEvent.type(box, "{Enter}");
    expect(share.createIntervention).not.toHaveBeenCalled();
    await userEvent.type(box, "First line{Shift>}{Enter}{/Shift}second line{Enter}{Enter}");
    expect(share.createIntervention).toHaveBeenCalledTimes(1);
    expect(share.createIntervention.mock.calls[0][0]).toMatchObject({ action: "instruct", text: "First line\nsecond line" });
    await act(async () => answer());
    expect(box).toHaveValue("");
    vi.unstubAllGlobals();
  });

  it("starts a new line with Enter on a touch screen", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
    bar();
    await userEvent.type(screen.getByLabelText("Instruction for the agent"), "One{Enter}two");
    expect(screen.getByLabelText("Instruction for the agent")).toHaveValue("One\ntwo");
    expect(share.createIntervention).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });

  it("keeps what was typed while an instruction was being sent", async () => {
    let accept!: (row: Intervention) => void;
    share.createIntervention.mockImplementationOnce(() => new Promise((resolve) => (accept = resolve)));
    bar();
    const box = screen.getByLabelText("Instruction for the agent");
    await userEvent.type(box, "Escalate refunds");
    await userEvent.click(button("Send instruction"));
    await userEvent.clear(box);
    await userEvent.type(box, "And check the policy");
    await act(async () => accept(fixtures["interventions.create.instruct"]));
    expect(box).toHaveValue("And check the policy");
  });

  it("clears the box once the instruction it holds is accepted", async () => {
    share.createIntervention.mockResolvedValueOnce(fixtures["interventions.create.instruct"]);
    bar();
    const box = screen.getByLabelText("Instruction for the agent");
    await userEvent.type(box, "Escalate refunds");
    await userEvent.click(button("Send instruction"));
    await vi.waitFor(() => expect(box).toHaveValue(""));
  });

  it("says when the instructions could not be loaded, rather than showing none", () => {
    bar({ instructionsError: new ApiError("network_error", "timed out") });
    expect(region()).toHaveTextContent("Instructions could not be loaded");
  });

  it("shows how far each instruction got", () => {
    bar({ instructions: [INSTRUCTION, { ...INSTRUCTION, id: "ivn_00000000000000000000000000000009", status: "not_applied", text: "Too late" }] });
    const [first, second] = screen.getAllByTestId("instruction");
    const reached = within(first)
      .getAllByRole("listitem")
      .map((stage) => [stage.textContent?.replace(/ \((done|not yet)\)$/, ""), stage.hasAttribute("data-reached")]);
    expect(reached).toEqual([
      ["Sent", true],
      ["Delivered", true],
      ["Confirmed", true],
      ["Read", false],
    ]);
    expect(first).toHaveTextContent(`From ${INSTRUCTION.actor.display_name} (name not verified)`);
    expect(within(second).getByText("Not applied")).toBeInTheDocument();
  });
});

describe("an agent that stopped asking for requests", () => {
  const SILENCE: Silence = { ms: 40_000, lastPollAt: "2026-12-28T12:26:46.736Z" };

  it("says for how long, beside what the server says about the pause, and to viewers too", () => {
    const { rerender } = bar({ control: { ...CONTROL, state: "paused" }, silence: SILENCE });
    const text =
      "The agent hasn't checked for requests for at least 40.0 s (last at 12:26:46.736 UTC). " +
      "It normally does about once a second. Until it does, nothing sent from here reaches it.";
    expect(screen.getByTestId("agent-silent")).toHaveTextContent(text);
    expect(screen.getByTestId("control-note")).toHaveTextContent("Paused");
    rerender({ session: { ...SESSION, participant: { ...ME, role: "viewer" } } });
    expect(screen.getByTestId("agent-silent")).toHaveTextContent(text);
  });

  it("gives no time for an agent that has never asked", () => {
    bar({ silence: { ms: 20_000, lastPollAt: null } });
    expect(screen.getByTestId("agent-silent")).toHaveTextContent(/^The agent hasn't checked for requests yet\. It normally/);
  });

  it("says nothing while it asks, or once the run has ended", () => {
    const { rerender } = bar();
    expect(screen.queryByTestId("agent-silent")).not.toBeInTheDocument();
    rerender({ silence: SILENCE, ended: true });
    expect(screen.queryByTestId("agent-silent")).not.toBeInTheDocument();
  });
});
