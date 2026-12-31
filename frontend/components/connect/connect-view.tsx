/**
 * How an agent gets onto Ghostwatch, after the design of 2026-12-28. The code is README's own ("Connect your own agent",
 * "With your own agent"); keep them the same. What isn't built is named as such and shows no code, because none exists.
 */
import type { ReactNode } from "react";

import { CopyButton } from "@/components/data/values";
import { Page } from "@/components/shell/page";

const INSTALL = "uv add --editable /path/to/ghostwatch/sdk/python";

const AGENT = `import ghostwatch as gw

gw.init(agent=gw.Agent(slug="price-checker", name="Price checker"))


@gw.tool(side_effects=False)  # it only reads
def find_price(item: str) -> dict:
    return {"item": item, "price": {"chair": 40, "lamp": 15}[item]}


@gw.tool  # it changes something; that is what Ghostwatch assumes unless you say otherwise
def save_price(item: str, price: int) -> None:
    print(f"saved {item}: {price}")


items = ["chair", "lamp"]
with gw.execution(input={"items": items}, controllable=True) as run:
    for item in items:
        price = find_price(item)["price"]
        with run.step("read_instructions"):
            for text in run.instructions():
                ...  # what people have sent since the last call; acting on it is up to the agent
        try:
            save_price(item, price)
        except gw.SideEffectBlocked as blocked:
            ...  # this call did not happen: a pause held it and there was an unread instruction, or nobody resumed; see blocked.reason`;

const NOT_BUILT = [
  { name: "Claude Code hooks", allows: "Watch and control", says: "For agents that run in Claude Code: held before each tool call." },
  { name: "Framework adapters", allows: "Watch and control", says: "For agents built with a framework: held before each node or tool." },
  { name: "Model gateway", allows: "Watch and control", says: "Held before each model call, without changing the agent's code. Not decided yet, because it would see prompts and API keys." },
  { name: "OpenTelemetry traces", allows: "Watch only", says: "Would show every step, but traces only flow one way, so the agent can't be paused or instructed." },
];

function Code({ label, children }: { label: string; children: string }) {
  return (
    <div className="relative mt-3">
      {/* It scrolls sideways, so it takes the focus: the keyboard has no other way to the end of a line. */}
      <pre tabIndex={0} aria-label={label} role="region" className="overflow-x-auto rounded-lg bg-background px-4 py-3 pr-10 font-mono text-xs leading-5 text-fg-muted">
        {children}
      </pre>
      <CopyButton value={children} label={`the ${label.toLowerCase()}`} className="absolute top-2 right-2 size-6" />
    </div>
  );
}

function Step({ title, children }: { title: string; children: ReactNode }) {
  return (
    <li className="border-t border-line-subtle px-5 py-4">
      <h3 className="text-13 font-medium">{title}</h3>
      {children}
    </li>
  );
}

export function ConnectView() {
  return (
    <Page title="Connect an agent" description="What Ghostwatch can watch and steer, and how to add yours.">
      <div className="flex w-full max-w-4xl flex-col gap-8">
        <section aria-labelledby="works-today">
          <h2 id="works-today" className="text-sm font-semibold">
            Works today
          </h2>
          <div className="mt-3 overflow-hidden rounded-xl border border-line-subtle bg-surface">
            <div className="px-5 py-4">
              <p className="flex flex-wrap items-baseline gap-x-3">
                <span className="text-sm font-semibold">Python SDK</span>
                <span className="text-xs text-completed">Ready to use</span>
              </p>
              <p className="mt-1 text-fg-muted">Watch and control. The agent can be held before each step, tool call or model call. It needs Python 3.10 or later.</p>
            </div>
            <ol>
              <Step title="1. Install it into your agent's environment">
                <p className="mt-1 text-fg-muted">It is not on PyPI, so it comes from a copy of the Ghostwatch repository.</p>
                <Code label="Install command">{INSTALL}</Code>
              </Step>
              <Step title="2. Wrap one run of the agent, and the functions it calls">
                <Code label="Example agent">{AGENT}</Code>
              </Step>
              <Step title="3. Say where Ghostwatch is, and run it">
                <p className="mt-1 text-fg-muted">
                  The SDK reads <code className="font-mono text-xs text-fg">GHOSTWATCH_API_URL</code> and <code className="font-mono text-xs text-fg">GHOSTWATCH_API_KEY</code> from
                  the agent&apos;s environment. Settings shows the address. The key is the one in the backend&apos;s <code className="font-mono text-xs text-fg">.env</code>. The run then
                  appears in the control room.
                </p>
              </Step>
            </ol>
          </div>
        </section>

        <section aria-labelledby="not-built">
          <h2 id="not-built" className="text-sm font-semibold">
            Not implemented
          </h2>
          <p className="mt-1 text-fg-muted">Ideas for agents that don&apos;t use the SDK. None of these works today.</p>
          <ul className="mt-3 overflow-hidden rounded-xl border border-line-subtle bg-surface">
            {NOT_BUILT.map((way) => (
              <li key={way.name} className="border-t border-line-subtle px-5 py-3 first:border-t-0">
                <p className="flex flex-wrap items-baseline gap-x-3">
                  <span className="font-medium">{way.name}</span>
                  <span className="text-xs text-fg-subtle">{way.allows}</span>
                </p>
                <p className="mt-0.5 text-fg-muted">{way.says}</p>
              </li>
            ))}
          </ul>
        </section>
      </div>
    </Page>
  );
}
