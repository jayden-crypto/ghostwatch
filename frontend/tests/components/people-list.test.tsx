import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PeopleList } from "@/components/live/people-list";
import type { ParticipantRef } from "@/lib/api/types";

const person = (id: string, display_name: string, role: ParticipantRef["role"] = "controller"): ParticipantRef => ({
  id,
  display_name,
  name_verified: false,
  role,
});
const ANN = person("ptc_1", "Ann");
const BEN = person("ptc_2", "Ben");
const VERA = person("ptc_3", "Vera", "viewer");

describe("PeopleList", () => {
  it("reads as one sentence: who is here, and who has control", () => {
    render(<PeopleList people={[ANN, BEN, VERA]} controllerId={ANN.id} youId={BEN.id} />);
    expect(screen.getByTestId("people-here").textContent).toBe("Here now (names not verified): Ann (has control) · you · Vera");
  });

  it("goes by id, not by name: two people called Ann, one of them you, with control", () => {
    render(<PeopleList people={[ANN, { ...BEN, display_name: "Ann" }]} controllerId={BEN.id} youId={BEN.id} />);
    expect(screen.getByTestId("people-here").textContent).toBe("Here now (names not verified): Ann · you (have control)");
  });

  it("says which link each of the others has", () => {
    render(<PeopleList people={[ANN, BEN, VERA]} controllerId={ANN.id} youId={BEN.id} />);
    const links = screen.getAllByRole("listitem").map((item) => item.querySelector("[data-link]")?.getAttribute("data-link") ?? null);
    expect(links).toEqual([null, "Controller link", "Viewer link"]);
  });

  it("keeps a name from reordering the text around it, and its initial out of the text", () => {
    render(<PeopleList people={[person("ptc_4", "שלום")]} controllerId={null} youId="ptc_9" />);
    const item = screen.getByRole("listitem");
    expect(within(item).getByText("שלום").tagName).toBe("BDI");
    expect(item).toHaveTextContent(/^שלום$/);
  });

  it("shows nothing when nobody is here", () => {
    const { container } = render(<PeopleList people={[]} controllerId={null} youId="ptc_1" />);
    expect(container).toBeEmptyDOMElement();
  });
});
