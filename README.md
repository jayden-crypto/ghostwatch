# Ghostwatch

> Your agents say they're working. Ghostwatch makes sure they actually are.

Ghostwatch is an observability and reliability platform for AI agents. An agent reports what it does through a small SDK. Ghostwatch records every step, flags runs that look wrong, investigates failures from the recorded evidence, and can replay a failed run safely against its recording.

This README covers the backend, the Python SDK, the demo and the dashboard (`frontend/`).

## How it fits together

- **The SDK** runs inside the agent's process. It sends each run's events to the backend's API in batches, and never slows down or breaks the agent if the backend is unreachable.
- **The backend** (FastAPI) stores those events in Postgres as they arrive and derives everything else from them: steps, traces, stats and anomalies. An investigation runs in the background when a run fails or times out, when it raises a high or critical anomaly, or when someone asks for one. Facts and confirmed root causes come from deterministic code.
- **Replays** run in the agent's own process too: a replay worker (part of the SDK) claims a requested replay from the API, runs the agent again against the recorded run and sends the result back.
- **The dashboard** (Next.js) reads everything through the same API.

Nothing but the backend touches the database. The full diagram and the reasons behind each choice are in [PROJECT_PLAN.md](PROJECT_PLAN.md#1-architecture).

## What you need

- Docker (for Postgres 16)
- [uv](https://docs.astral.sh/uv/) and Python 3.12
- Node.js and npm, for the dashboard: Node.js 22.22.2 or later on 22, 24.15 or later on 24, or 26 and later (from jsdom; the app itself declares 22 or later). The CI uses Node.js 24.

## Run it

```bash
cp .env.example .env
```
```bash
docker compose up -d
```
```bash
cd backend && uv run alembic upgrade head && uv run uvicorn app.main:app
```

The last command is also the one to repeat after you update the code: it brings the database up to date first.

The API is at `http://localhost:8000/api/v1` and its live OpenAPI page at `http://localhost:8000/docs`. [docs/API.md](docs/API.md) is the reference, with examples captured from a real seeded server.

## Demo

Everything below goes through the SDK and the API. The demo never touches the database, and its three agents run on small deterministic fake services, so it needs no network and no API key.

Seed a week of history for the three demo agents:

```bash
cd demo && uv run python seed.py --all
```

Run one scenario live and see what Ghostwatch recorded (`list` shows them all):

```bash
cd demo && uv run python run_scenario.py schema-change
```

That run fails with `KeyError: 'results'`, and Ghostwatch confirms the root cause from the evidence. Every scenario runs the same way:

| Command | Agent | What happens |
|---|---|---|
| `run_scenario.py healthy <agent>` | any of the three | A normal run |
| `run_scenario.py schema-change` | research-assistant | The search API changed its answer's shape; the run fails, and the investigation is `confirmed` |
| `run_scenario.py ghost-invoice` | invoice-processor | The validation service is down, and the agent swallows the error and reports success; Ghostwatch raises a critical `ghost_completion` anomaly and confirms why |
| `run_scenario.py rate-limit` | support-triage | The knowledge base answers HTTP 429 twice before it succeeds; the run is flagged for `excessive_retries` |
| `run_scenario.py slow` | support-triage | The knowledge base takes about 6 seconds, so the run can be watched while it is still running |

The three agents are `research-assistant`, `invoice-processor` and `support-triage`. [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) is the full demo, step by step.

To replay the schema-change run, start a replay worker in one terminal:

```bash
cd demo && uv run python replay.py worker --fixed
```

and request a sandbox replay in another, with the execution id the scenario printed:

```bash
cd demo && uv run python replay.py request <execution_id>
```

With `--fixed` the worker runs the agent with its parser fix and the outcome is `fixed`. Without it the agent runs as it shipped and the outcome is `same_failure`.

A sandbox replay never runs a tool with side effects. Calls the original run made return their recorded outputs. A call it never made runs only if it is a model call or a tool declared free of side effects; any other tool is blocked. That includes calls from threads and processes that the agent starts during the replay. Give the replay worker a program of its own: while it runs a sandbox replay, such tools are refused for every agent in its program.

## Connect your own agent

The SDK needs Python 3.10 or later and has no dependencies. It is not on PyPI, so install it from this repository into your agent's environment:

```bash
uv add --editable /path/to/ghostwatch/sdk/python
```

or, without uv, `pip install -e /path/to/ghostwatch/sdk/python`. Then wrap one run of the agent, and the functions it calls:

```python
import ghostwatch as gw

gw.init(agent=gw.Agent(slug="price-checker", name="Price checker"))


@gw.tool(side_effects=False)  # it only reads
def find_price(item: str) -> dict:
    return {"item": item, "price": {"chair": 40, "lamp": 15}[item]}


@gw.tool  # it changes something; that is what Ghostwatch assumes unless you say otherwise
def save_price(item: str, price: int) -> None:
    print(f"saved {item}: {price}")


for item in ["chair", "lamp", "table"]:
    try:
        with gw.execution(input={"item": item}) as run:
            found = find_price(item)
            save_price(item, found["price"])
            run.output = found
    except KeyError:
        print(f"no price for {item}")
```

The SDK reads the address and the key from the agent's environment. It does not read `.env`:

```bash
export GHOSTWATCH_API_URL=http://localhost:8000/api/v1
```
```bash
export GHOSTWATCH_API_KEY=change-me-local-ingest-key
```

The key is the one in `.env`. Run the agent: its runs are on the dashboard's Executions page, or at `http://localhost:8000/api/v1/executions`. The third one fails, and a failed run is investigated by itself: open it to see the report. For any other finished run, press Investigate there.

Also useful: `@gw.llm_call(model="...")` records a model call and its tokens, `with run.step("plan", type="reasoning"):` records anything that is not a function, and `run.log("...")` adds a line. `run.id` is the id you see on the dashboard; Ghostwatch assigns it in the background, so it is `None` until then. Call `gw.flush()` first if you need it right away. `demo/agents/` has four complete agents.

What is left to send goes out when the program ends, and when a child process of `multiprocessing` ends. If a process is killed, what it recorded in about the last half second is lost. That includes the workers of `with multiprocessing.Pool() as pool:`, which Python kills at the end of the block, so call `gw.flush()` at the end of their task.

`gw.init` counts for the whole program: a run belongs to the agent that was named last when it starts, in all threads. Agents that work at the same time need a process each.

Inputs and outputs are recorded as they are. Nothing is blanked out, so a key or password that a tool takes as an argument is stored, and shown to everybody who can open the run.

Ghostwatch never stops your agent when something is wrong with the recording. It says so in a warning on stderr instead:

| Warning says | Do this |
|---|---|
| `unreachable at http://...` | Start the backend, or correct `GHOSTWATCH_API_URL` |
| `HTTP 404 from http://...` | The address must end in `/api/v1` |
| `wrong answer from http://...` | Something other than Ghostwatch listens at this address, for example another app on port 8000 |
| `HTTP 401` or `no API key configured` | Set `GHOSTWATCH_API_KEY` to the value in the backend's `.env` |
| `HTTP 500` | Is Postgres running (`docker compose up -d`), and is the database up to date (`cd backend && uv run alembic upgrade head`)? The backend's own output has the details |

### Replay your agent's runs

The dashboard's Replay button only asks for a replay. A **replay worker** does it: a program of its own that has your agent's code. Give it a function that takes a run's input and does the whole run:

```python
import ghostwatch as gw


@gw.tool(side_effects=False)
def find_price(item: str) -> dict:
    return {"item": item, "price": {"chair": 40, "lamp": 15}[item]}


@gw.tool
def save_price(item: str, price: int) -> None:
    print(f"saved {item}: {price}")


def check_price(input: dict) -> None:
    with gw.execution(input=input) as run:
        found = find_price(input["item"])
        save_price(input["item"], found["price"])
        run.output = found


worker = gw.ReplayWorker()
worker.register(gw.Agent(slug="price-checker", name="Price checker"), check_price)
worker.run_forever()
```

The slug must be the one of the recorded runs, and the worker needs the same two environment variables as the agent. A replay stays "Pending" until a worker for its agent runs.

In a sandbox replay, a call gets what the same call returned in the original run, or fails as it did there. So a replay tests changes in `check_price`, the code around the tools. A change inside `find_price` has no effect there. Three things to know:

- **Results come back as JSON.** A list, a text, a number and a dict whose keys are texts come back the same. A tuple or set comes back as a list, a dict's other keys as text, and anything else, such as a dataclass or a date, as text. So let decorated functions return plain values.
- **A function that yields its results one by one** can't be replayed. Decorate one that returns the whole result.
- **A tool with side effects that the original run never called is blocked,** and the replay fails there. So a fix that gets further than the original run can end at such a tool.

### Limit what a tool may be called with

```python
@gw.tool(limits=[gw.max_value("amount", 200)])
def refund(order_id: str, amount: float) -> dict:
    return bank.refund(order_id, amount)
```

A call over the limit raises the anomaly `tool_limit` (high). A new limit only observes: the call still runs. Once you have seen that it flags the right calls, let it stop them:

```python
@gw.tool(limits=[gw.max_value("amount", 200, mode="enforce")])
```

The tool then isn't called, and the agent gets a `gw.ToolLimitExceeded`. It can catch it and do something else, such as asking a person.

You can also limit how often one run may call a tool, and which tools an agent may call at all. Both take the same `mode`:

```python
@gw.tool(limits=[gw.max_calls(20, mode="enforce")])
def send_email(to: str, text: str) -> None: ...

gw.init(agent=gw.Agent(slug="support", name="Support", allowed_tools=["lookup_order", "send_email"], allowed_tools_mode="enforce"))
```

- **`max_calls` counts every call that was let through, so failed ones and retries too.** Outside a run it counts from the start of the program and never starts again, so there an enforced limit stops the tool for good.
- **`allowed_tools` takes the names that the steps show,** and only knows functions with `@gw.tool`.
- **For `max_value`, a value that is missing or not a number counts as over the limit,** so `enforce` stops it too.
- **Only a highest value can be declared.** A negative amount is below it, so check for that in the tool itself.
- **A limit also holds outside a run and without Ghostwatch.** It is checked in your own process.
- **Try it on a past run:** add the limit and [replay the run](#replay-your-agents-runs). The recorded call is blocked, and nothing real is touched. If your agent fails because of it, the replay says "Regressed", because the first run completed.
- **It protects against mistakes, not against hostile code.** Only calls through the decorated function are covered.

## Share and control a run

Other people can watch a run live in their browser, and pause it, resume it or send it instructions. Two kinds of link exist: a viewer link only watches, a controller link also steers. One person at a time has control; others can ask for it. People type a name to join, and nobody checks it.

To try it with a ready-made agent, stop the dashboard if it is running and start everything with one command. It uses a database of its own and builds the dashboard first:

```bash
cd backend && uv run python -m scripts.share_stack
```

Then start the agent in another terminal. It prints both links and waits for you:

```bash
cd demo && uv run python share_demo.py
```

### With your own agent

Say `controllable=True`, and read the instructions wherever the agent can act on them:

```python
with gw.execution(input={"items": items}, controllable=True) as run:
    for item in items:
        price = find_price(item)["price"]
        with run.step("read_instructions"):
            for text in run.instructions():
                ...  # what people have sent since the last call; acting on it is up to the agent
        try:
            save_price(item, price)
        except gw.SideEffectBlocked as blocked:
            ...  # the run was paused and nobody resumed it, so this call did not happen; blocked.reason says more
```

A pause takes effect before the next step; a call that is already running is not interrupted. After a resume, the step that was held runs first, and only then can the agent read what people wrote during the pause. That is why the example reads the instructions in a step of its own, right before the tool that matters. If the pause lands on `save_price` itself, the instruction comes too late for that one call.

A pause holds the agent for ten minutes at most (`max_pause_s`). Then it goes on, but tools with side effects stay blocked until somebody resumes the run. The same happens when Ghostwatch can't be reached for 30 seconds during a pause (`unreachable_s`). The details are in [docs/API.md](docs/API.md#run-control-in-the-sdk).

People who open a link never reach the backend or the dashboard, only two small servers that serve the share page and nothing else. Put the page's address in `.env`, so that links are complete, and restart the backend:

```bash
SHARE_PUBLIC_ORIGIN=http://localhost:3001
```

Add two lines to `frontend/.env.local`, next to the two for live mode:

```bash
SHARE_PUBLIC_ORIGIN=http://localhost:3001
SHARE_GATEWAY_URL=http://127.0.0.1:8002
```

Then start both, each in its own terminal, after `npm run build`:

```bash
cd backend && uv run uvicorn app.share_gateway:app --port 8002 --timeout-graceful-shutdown 3
```
```bash
cd frontend && npm run start:share
```

Start your agent, open its run in the dashboard while it is running, and press Share. A link lasts 24 hours and can be revoked in the same dialog. These links work on this computer only. `share_stack --tunnel` puts the share page on the internet through Tailscale Funnel: anybody who has a link can then see everything the run records, so share only what they may see.

## Dashboard

The dashboard is a Next.js app in `frontend/`. It reads everything through the API; it never touches the database.

| Page | What it shows |
|---|---|
| Overview `/` | Run totals, success rate, average duration and open anomalies for the last 24 hours, 7 days or 30 days, a trend chart, agent health and recent runs |
| Agents `/agents` | Each agent's health, success rate and last run; an agent's page has its own numbers, runs and anomalies |
| Executions `/executions` | Every run, with filters and sorting that stay in the URL |
| Trace `/executions/{id}` | One run step by step: a waterfall, the raw event log, each step's input and output, and its investigation |
| Traces `/traces` | Open a trace by execution id, or pick a recent run |
| Anomalies `/anomalies` | What the detection rules flagged, most severe first, with the evidence; acknowledge, resolve or reopen each one |
| Investigations `/investigations` | Each report's facts (each linked to the step it comes from), hypotheses and root cause |
| Replays `/replays` | Replays and how each compares with the original run; a replay is requested from the trace page |
| Settings `/settings` | Where the data comes from, the backend's health and which investigation provider it uses |

The CI runs it on Node.js 24.

### Mock or live

- **Mock** (the default) serves the example data in `frontend/mocks/sample-data/` from inside the browser. It needs no backend and sends it no request.
- **Live** reads the backend's API.

`/settings` says which one you are looking at. The mode and the API address go in `frontend/.env.local`; for live mode against the backend above:

```bash
NEXT_PUBLIC_API_MODE=live
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000/api/v1
```

Any mode other than `live` means mock. [.env.example](.env.example) has both variables under FRONTEND.

### Run it

```bash
cd frontend && npm ci && npm run build && npm run start
```

Open `http://localhost:3000`. Use `localhost`, not `127.0.0.1`: the backend accepts browser requests only from the origins in `CORS_ORIGINS` (`.env`), which defaults to `http://localhost:3000`.

Both variables are fixed when the app is built. After changing `.env.local`, run `npm run build` again before `npm run start`; restarting alone keeps the old values. `npm run dev` starts a development server instead, which reads `.env.local` when it starts.

### Tests

```bash
cd frontend && npm run typecheck && npm run lint && npm test
```
```bash
cd frontend && npm run test:e2e
```

The end-to-end tests build the app in mock mode, serve it on port 3100 and drive it with Playwright: Edge on Windows, Playwright's Chromium elsewhere (install it once with `npx playwright install chromium`). They leave that mock build in `frontend/.next`, so run `npm run build` again before `npm run start` in live mode; `/settings` shows Mock until you do.

## Investigation providers

Investigations run on `LLM_PROVIDER=rule_based` by default. That provider is deterministic code: it needs no API key, makes no network calls and costs nothing. The demo, the seeded data, the tests and every example in `docs/API.md` were produced with it.

`LLM_PROVIDER=fable` is optional. It asks Anthropic's Claude Fable model to propose additional hypotheses, which must cite the recorded facts and can never mark a root cause as confirmed. It needs `ANTHROPIC_API_KEY` in `.env`, and each investigation is a paid API call. This provider has been tested with a fake client only; it has not been run against the real API.

Either way, facts, anomaly detection and confirmed root causes come from deterministic code, and each investigation records which provider produced it.

## Tests

```bash
cd backend && uv run ruff check . && uv run pytest -q
```
```bash
cd sdk/python && uv run pytest -q
```

The backend tests need the compose Postgres running; they use a separate `ghostwatch_test` database.

## Where things are

| Path | What |
|---|---|
| `backend/` | FastAPI service: ingestion, traces, stats, anomalies, investigations, replays |
| `sdk/python/` | The `ghostwatch` SDK: zero dependencies, never slows down or breaks the agent |
| `demo/` | Three demo agents, fake services, seeding, scenarios, the replay worker |
| `frontend/` | The dashboard (Next.js) |
| `docs/API.md` | API reference. The code decides: `/docs` on a running backend is generated from it |
| `PROJECT_PLAN.md`, `CONTRIBUTING.md` | Plan, ownership and how to contribute |

## Limits to know about

- Authentication is a single ingestion key for the endpoints the SDK writes to. Read endpoints are unauthenticated and meant for localhost.
- Nothing is labelled "Not implemented": every endpoint the dashboard uses is built, and no dashboard page needs the label.
- `cost_usd` uses Anthropic's published list prices for models in the price table and is unknown (`null`) for anything else, including the demo's fake model.
