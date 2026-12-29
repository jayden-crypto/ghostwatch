import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MAX_SHOWN, PeopleHere } from "@/components/control/people-here";
import type { ParticipantRef } from "@/lib/api/types";

const person = (n: number, display_name = `P${n}`): ParticipantRef => ({
  id: `ptc_${String(n).padStart(32, "0")}`,
  display_name,
  name_verified: false,
  role: "viewer",
});

const row = () => screen.getByTestId("people-here");

describe("PeopleHere", () => {
  it("shows nothing when nobody is here", () => {
    const { container } = render(<PeopleHere people={[]} controllerId={null} youId={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("says who has control and who is you by id, not by name", () => {
    // Two people typed the same name.
    const [dana, other] = [person(1, "Dana"), person(2, "Dana")];
    render(<PeopleHere people={[dana, other, person(3, "Sam")]} controllerId={other.id} youId={dana.id} />);
    expect(row()).toHaveTextContent("Here now (names not verified): you · Dana (has control) · Sam");
    expect(row().textContent!.match(/not verified/g)).toHaveLength(1);
  });

  it("isolates each name, so a right-to-left one can't reorder the words around it", () => {
    const names = ["\u05d3\u05e0\u05d4", "Sam"];
    render(<PeopleHere people={[person(1, names[0]), person(2, names[1])]} controllerId={person(1).id} youId={null} />);
    expect([...row().querySelectorAll("bdi")].map((name) => name.textContent)).toEqual(names);
  });

  it("says you have control when you do", () => {
    const you = person(1, "Dana");
    render(<PeopleHere people={[you, person(2, "Sam")]} controllerId={you.id} youId={you.id} />);
    expect(row()).toHaveTextContent("Here now (names not verified): you (have control) · Sam");
  });

  it("folds the rest into +N more, keeping the controller and you, and opens the full list", () => {
    const people = Array.from({ length: 8 }, (_, index) => person(index + 1));
    render(<PeopleHere people={people} controllerId={people[7].id} youId={people[6].id} />);
    expect(row()).toHaveTextContent("Here now (names not verified): P1 · P2 · P3 · you · P8 (has control) · +3 more");
    fireEvent.click(screen.getByRole("button", { name: "+3 more" }));
    expect(row()).toHaveTextContent("P1 · P2 · P3 · P4 · P5 · P6 · you · P8 (has control)");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it(`shows up to ${MAX_SHOWN} people without folding`, () => {
    const people = Array.from({ length: MAX_SHOWN }, (_, index) => person(index + 1));
    render(<PeopleHere people={people} controllerId={null} youId={null} />);
    expect(screen.queryByRole("button")).toBeNull();
    expect(row()).toHaveTextContent("P1 · P2 · P3 · P4 · P5");
  });
});
