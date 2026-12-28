import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/errors";
import { expectedEffects } from "@/lib/expected";
import type { AnomalyType, Severity } from "@/lib/api/types";
import { formatRelative } from "@/lib/format";
import { createMockApi, type MockState } from "@/lib/api/mock";
import { fixtures } from "@/mocks/fixtures";

let state: MockState = null;
let mock = createMockApi({ latency: () => 0, state: () => state });
// The components reach the API through this object, so each test can swap in a fresh mock.
const api = new Proxy({}, { get: (_target, method: string) => (mock as unknown as Record<string, unknown>)[method] });
vi.mock("@/lib/api/client", () => ({ api }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(window.location.search),
  useRouter: () => ({ push: vi.fn() }),
}));

const { AgentView } = await import("@/components/agents/agent-view");
const { AgentsView } = await import("@/components/agents/agents-view");
const { AnomaliesView } = await import("@/components/anomalies/anomalies-view");
const { AnomalyCard } = await import("@/components/anomalies/anomaly-card");

const wrap = (ui: ReactElement) =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

const allAnomalies = fixtures["anomalies.list"].items;
const ghost = allAnomalies.find((anomaly) => anomaly.type === "ghost_completion")!;
const agents = fixtures["agents.list"].items;

beforeEach(() => {
  state = null;
  mock = createMockApi({ latency: () => 0, state: () => state });
  window.history.replaceState(null, "", "/");
});

describe("AnomalyCard", () => {
  it("shows the rule's explanation verbatim, the rule id and a link to the execution", () => {
    wrap(<AnomalyCard anomaly={ghost} />);
    expect(screen.getByText(ghost.explanation)).toBeInTheDocument();
    expect(screen.getByText("ghost_completion.v1")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open execution" })).toHaveAttribute("href", `/executions/${ghost.execution_id}?anomaly=${ghost.id}`);
  });

  it("keeps evidence behind a toggle and links step and event evidence to the trace", async () => {
    const user = userEvent.setup();
    const retries = allAnomalies.find((anomaly) => anomaly.type === "excessive_retries")!;
    wrap(<AnomalyCard anomaly={retries} />);
    expect(screen.queryByRole("link", { name: "Open step" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Evidence · 2 items/ }));
    const links = screen.getAllByRole("link", { name: "Open step" });
    expect(links).toHaveLength(2);
    expect(links[0].getAttribute("href")).toBe(`/executions/${retries.execution_id}?step=${retries.evidence[0].ref_id}`);
  });

  it.each([
    ["open", ["Acknowledge", "Mark as expected…", "Resolve"]],
    ["acknowledged", ["Mark as expected…", "Resolve", "Reopen"]],
    ["expected", ["Reopen"]],
    ["resolved", ["Reopen"]],
  ] as const)("offers the right actions for a %s anomaly", (status, labels) => {
    wrap(<AnomalyCard anomaly={{ ...ghost, status }} />);
    const actions = screen.getAllByRole("button").map((button) => button.textContent).filter((text) => !text?.startsWith("Evidence"));
    expect(actions).toEqual(labels);
  });

  it("changes the status through the API and says so when the API refuses", async () => {
    const user = userEvent.setup();
    wrap(<AnomalyCard anomaly={ghost} />);
    await user.click(screen.getByRole("button", { name: "Acknowledge" }));
    await waitFor(async () => expect((await mock.getAnomaly(ghost.id)).status).toBe("acknowledged"));

    mock = { ...mock, updateAnomaly: async () => Promise.reject(new ApiError("not_found", "PATCH /anomalies is not available.", 404)) };
    await user.click(screen.getByRole("button", { name: "Resolve" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The status could not be changed: PATCH /anomalies is not available.");
  });
});

describe("Mark as expected", () => {
  const spike = { ...ghost, type: "duration_spike", severity: "medium" } as const;

  it("says what it changes, in visible text, before anything is changed", async () => {
    const user = userEvent.setup();
    wrap(<AnomalyCard anomaly={spike} />);
    const opener = screen.getByRole("button", { name: "Mark as expected…" });
    expect(opener).toHaveAttribute("aria-expanded", "false");
    await user.click(opener);
    expect(opener).toHaveAttribute("aria-expanded", "true");
    const explanation = screen.getByRole("region", { name: "What marking this as expected changes" });
    expect(explanation).toHaveTextContent(`This says it is normal for ${ghost.agent_name} from now on.`);
    expect(explanation).toHaveTextContent("flagged only above at least 1.5 times the time this run took");
    expect((await mock.getAnomaly(ghost.id)).status).toBe("open");

    await user.click(within(explanation).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("region", { name: "What marking this as expected changes" })).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
    expect((await mock.getAnomaly(ghost.id)).status).toBe("open");

    await user.click(opener);
    await user.click(screen.getByRole("button", { name: "Mark as expected" }));
    await waitFor(async () => expect((await mock.getAnomaly(ghost.id)).status).toBe("expected"));
    await waitFor(() => expect(screen.queryByRole("region", { name: "What marking this as expected changes" })).not.toBeInTheDocument());
  });

  it("isn't offered while the run is going, and says why", async () => {
    const [running] = (await mock.listExecutions({ status: ["running"] })).items;
    wrap(<AnomalyCard anomaly={{ ...ghost, execution_id: running.id }} />);
    expect(await screen.findByText("The run is still going. This can be marked as expected once it has ended.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Mark as expected/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Acknowledge" })).toBeInTheDocument();
  });

  it("shows the API's refusal, and keeps the explanation open", async () => {
    const user = userEvent.setup();
    mock = { ...mock, updateAnomaly: async () => Promise.reject(new ApiError("conflict", "The execution is still running.", 409)) };
    wrap(<AnomalyCard anomaly={ghost} />);
    await user.click(screen.getByRole("button", { name: "Mark as expected…" }));
    await user.click(screen.getByRole("button", { name: "Mark as expected" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The status could not be changed: The execution is still running.");
    expect(screen.getByRole("region", { name: "What marking this as expected changes" })).toBeInTheDocument();
  });

  it("says something true for each type and severity", () => {
    const text = (type: AnomalyType, severity: Severity = "high") => expectedEffects({ type, severity }).join(" ");
    expect(text("unexpected_pattern")).toContain("The tools this run used are known from then on");
    expect(text("token_spike")).toContain("1.5 times the tokens this run used");
    expect(text("repeated_step")).toContain("may_repeat=True");
    for (const type of ["ghost_completion", "repeated_tool_failure", "excessive_retries", "run_limit_exceeded"] as const) {
      expect(text(type)).toContain("A later run with the same problem is flagged again.");
    }
    // Only medium and above keep a run out of the baseline; and nothing says that it counts "again".
    expect(text("unexpected_pattern", "low")).toContain("doesn't keep a run out of the agent's baseline");
    expect(text("duration_spike", "medium")).toContain("no longer keeps the run out");
    expect(text("duration_spike", "medium")).not.toMatch(/counts .*again/);
  });
});

describe("Anomalies page", () => {
  it("shows open anomalies by default, grouped most severe first", async () => {
    wrap(<AnomaliesView />);
    const groups = await screen.findAllByRole("region", { name: /^(Critical|High|Medium|Low)/ });
    expect(groups.map((group) => within(group).getAllByRole("heading", { level: 2 })[0].textContent?.replace(/\d+$/, ""))).toEqual(["Critical", "High", "Medium"]);
    const shown = screen.getAllByRole("article");
    expect(shown).toHaveLength(allAnomalies.filter((anomaly) => anomaly.status === "open").length);
    // The critical anomaly's evidence is open without a click.
    expect(within(groups[0]).getByRole("button", { name: /Evidence/ })).toHaveAttribute("aria-expanded", "true");
  });

  it("pins a linked anomaly even when the filters would hide it", async () => {
    const resolved = allAnomalies.find((anomaly) => anomaly.status === "resolved")!;
    window.history.replaceState(null, "", `/anomalies?anomaly=${resolved.id}&severity=critical`);
    wrap(<AnomaliesView />);
    const pinned = within(await screen.findByRole("region", { name: "Linked anomaly" }));
    expect(await pinned.findByRole("heading", { name: resolved.title })).toBeInTheDocument();
    expect(pinned.getByText("Resolved")).toBeInTheDocument();
  });

  it("says there are no open anomalies when there are none", async () => {
    state = "empty";
    wrap(<AnomaliesView />);
    expect(await screen.findByText("No open anomalies")).toBeInTheDocument();
  });
});

describe("Agents", () => {
  it("lists every agent with the health and success rate the API reports", async () => {
    // The fixtures are dated, so the clock is pinned to three days after the latest run: the test checks the relative form
    // whatever today's date is.
    const starts = agents.flatMap((agent) => (agent.stats.last_execution ? [Date.parse(agent.stats.last_execution.started_at)] : []));
    const now = Math.max(...starts) + 3 * 86_400_000;
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(now);
    try {
      // The mock moves a running execution to "now", so it is built on the pinned clock and its rows are the expected ones.
      mock = createMockApi({ latency: () => 0, state: () => state });
      const shown = (await mock.listAgents({ limit: 200 })).items;
      expect(shown.map((agent) => agent.id).sort()).toEqual(agents.map((agent) => agent.id).sort());
      wrap(<AgentsView />);
      for (const agent of shown) {
        const row = (await screen.findByRole("link", { name: `Open agent ${agent.name}` })).closest("tr")!;
        expect(within(row).getByText(agent.slug)).toBeInTheDocument();
        const last = agent.stats.last_execution;
        if (last) expect(row.querySelector(`time[datetime="${last.started_at}"]`)).toHaveTextContent(formatRelative(last.started_at, now));
        else expect(within(row).getByText("Never run")).toBeInTheDocument();
      }
    } finally {
      vi.useRealTimers();
    }
    const idle = screen.getByRole("link", { name: "Open agent PR Reviewer" }).closest("tr")!;
    expect(within(idle).getByText("Idle")).toBeInTheDocument();
    // Success rate and average duration are unknown for an agent that never ran: dashes, not 0% and 0 ms.
    expect(within(idle).getAllByText("—")).toHaveLength(2);
    expect(within(idle).queryByText("0%")).not.toBeInTheDocument();
  });

  it("shows one agent's own numbers, runs and anomalies", async () => {
    const digest = agents.find((agent) => agent.slug === "ticket-digest")!;
    wrap(<AgentView agentId={digest.id} />);
    expect(await screen.findByRole("heading", { level: 1, name: /Ticket Digest/ })).toBeInTheDocument();
    const totals = within(screen.getByRole("region", { name: "Totals for this agent" }));
    expect(within(totals.getByText("Executions").parentElement!).getByText(String(digest.stats.total_executions))).toBeInTheDocument();
    expect(within(totals.getByText("Timed out").parentElement!).getByText(String(digest.stats.timed_out))).toBeInTheDocument();
    const own = allAnomalies.filter((anomaly) => anomaly.agent_id === digest.id);
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(own.length));
    // Open anomalies come before acknowledged and resolved ones.
    const statuses = screen.getAllByRole("article").map((card) => card.querySelector("[data-enum=AnomalyStatus]")!.textContent);
    expect(statuses).toEqual([...statuses].sort((a, b) => ["Open", "Acknowledged", "Resolved"].indexOf(a!) - ["Open", "Acknowledged", "Resolved"].indexOf(b!)));
  });

  it("says so when the agent does not exist", async () => {
    wrap(<AgentView agentId="agt_ffffffffffffffffffffffffffffffff" />);
    expect(await screen.findByText("This agent does not exist")).toBeInTheDocument();
  });
});
