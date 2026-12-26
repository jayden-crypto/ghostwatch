import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/errors";
import type { ShareApi } from "@/lib/api/share-client";
import type { Intervention, RunControl, ShareSession } from "@/lib/api/types";
import { fixtures } from "@/mocks/fixtures";

const share = { createIntervention: vi.fn<ShareApi["createIntervention"]>() };
vi.mock("@/lib/api/share-client", () => ({ shareApi: share }));
const { ControlBar } = await import("@/components/live/control-bar");

const SESSION: ShareSession = fixtures["share.session"];
const ME = SESSION.participant;
const CONTROL: RunControl = { ...fixtures["control.get"], state: "running", controller: ME };
const INSTRUCTION: Intervention = fixtures["share.interventions"].items[0];

function bar({
  session = SESSION,
  control = CONTROL,
  instructions = [] as Intervention[],
  ended = false,
  onSent = vi.fn(),
  instructionsError = null as unknown,
} = {}) {
  render(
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
    />,
  );
  return { onSent };
}

const button = (name: string) => screen.getByRole("button", { name });
const region = () => screen.getByRole("region", { name: "Run control" });

beforeEach(() => {
  share.createIntervention.mockReset().mockResolvedValue(fixtures["interventions.create.pause"]);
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

  it("allows nothing but instructions while a resume is on its way", () => {
    bar({ control: { ...CONTROL, state: "resume_requested" } });
    expect(button("Pause")).toBeDisabled();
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

  it("gives no buttons to someone on a controller link who does not have control", () => {
    const other = { ...ME, id: "ptc_00000000000000000000000000000009", display_name: "Sam" };
    bar({ control: { ...CONTROL, controller: other } });
    expect(region()).toHaveTextContent("Sam (name not verified) has control.");
    expect(region()).toHaveTextContent(/Taking over control isn't implemented yet/);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("turns off once the run has ended, whatever the state says", () => {
    bar({ control: { ...CONTROL, state: "paused", paused_ms: 4_000 }, ended: true });
    expect(region()).toHaveTextContent(/The run has ended, so it can't be paused or instructed any more\. It was paused for 4\.0 ?s in all\./);
    expect(within(region()).queryByText("Paused")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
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
