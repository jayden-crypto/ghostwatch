# Multiplayer: the build plan

Multiplayer lets teammates join a live agent run by link, watch it, pause it, send it an instruction and resume it.
This is the plan Jayden and Adit agreed on. As of 2026-12-25:

- **What it holds:** decisions, design, tasks and order, and the rules for the parts of M2 that aren't built yet
  (section 10). What is built is described in `docs/API.md`. Mentions of a contract are from before 2026-12-28, when it
  was dropped (`CONTRIBUTING.md`, "Changing the API").
- **Where things stand** is in `backend/PROGRESS.md` and `frontend/PROGRESS.md`, not here.
- **v1 keeps working.** Multiplayer is additive. v1 is also kept as the tag `ghostwatch-v1` and as `archive/*-v1`
  branches, which are never deleted or rewritten.

## 1. Decisions

- **Identity:** share links grant viewer or controller rights. Names are typed by the user and are not verified.
- **Realtime:** Server-Sent Events, backed by Postgres LISTEN/NOTIFY, with polling as the fallback.
- **Branching:** a `multiplayer` integration branch, with `feature/jayden-mp-*` and `feature/adit-mp-*` PRs into it.
- **A. Pause safety:** tools with side effects never fail open. If a pause runs past its limit, or Ghostwatch is
  unreachable mid-pause, they raise `SideEffectBlocked` until the SDK sees an explicit resume. Only steps without side
  effects continue (section 3).
- **B. Order:** M1 is a thin end-to-end slice: one share link, the live stream, pause, resume, instruct, and an audit row
  for each. Presence, leases and hand-off come in M2. Until then a run has at most one controller link, and only one
  person can claim it.
- **C. Remote demo:** it has to work over a free tunnel. The tunnel only reaches a share-only frontend and a separate
  share gateway, and everything there needs a token scoped to one run. Demo data only.
- **D. Local model:** an optional Ollama mode for the demo agent, so that an instruction really changes what it does. The
  scripted mode stays as the backup.
- **Cost:** nothing here may cost money.

## 2. How the remote demo is wired (change C)

```
remote browser ──HTTPS──▶ free tunnel ──▶ frontend in share-only mode   127.0.0.1:3001
                                            ├─ /live page and its assets
                                            └─ /api/v1/share/*  ──▶  share gateway   127.0.0.1:8002 ──▶ ghostwatch_demo DB
host's browser ──▶ full dashboard   localhost:3000 ──▶ main API   127.0.0.1:8001   (never tunnelled)
demo agent (SDK) ──▶ main API: ingest and command polling, both with the API key
```

Ports:
- The demo stack's API uses 8001, so it can run next to the dev API on 8000.
- `NEXT_PUBLIC_API_BASE_URL` is fixed when the frontend is built, so the demo build is made with it pointing at 8001.

**Why a separate gateway.** A tunnel client connects from the host itself, so a tunnelled request looks like localhost to the server. "Through the tunnel" therefore can't be detected by address. Instead, the gateway is its own process.
- It runs the same backend code, but its app factory mounts only the share router.
- FastAPI's `/docs`, `/redoc` and `/openapi.json` are turned off there, because they would otherwise answer without a token.
- Every v1 path returns 404 there. That covers agents, executions (list, get, create, trace and events), stats, anomalies (including PATCH), investigations (including POST), replays (including create, live replays and claim), health and ingest.
- Every share route except `join` needs the participant cookie, and `join` needs the link token.
- No route takes an execution id. The run comes from the credential.
- A test enumerates the gateway's routes, plus the docs paths and every v1 path. It fails if any of them answers without valid credentials for its own run.

**Why a share-only frontend.** It is the same production build as the dashboard, started a second time on port 3001 with a share-only flag.
- It serves only `/live`, its assets, and a forwarder from `/api/v1/share/*` to the gateway's fixed address. Everything else returns 404.
- One public origin means the share API is same-origin. The cookie works with a plain `EventSource`, and nobody has to set up CORS.
- As a second layer of protection, the dashboard already fetches all data in the browser from `NEXT_PUBLIC_API_BASE_URL`. That is a `localhost` address, so a remote dashboard page would reach the viewer's own machine, not the host. In v1's frontend there is no proxy to the v1 API and no server-side data fetch:
  - `next.config.ts` has no rewrites.
  - Pages pass only config to client views.
  - Every component that uses the data hooks is a client component.
  - A3 rechecks this.
- The forwarder tells the gateway whether the page is on HTTPS, which decides if the cookie is `Secure`. It can't see that behind a tunnel, so it takes the scheme from `SHARE_PUBLIC_ORIGIN`. The demo stack script starts the backend and the share-only frontend with the same value.

**Main API.** The v1 endpoints keep their behaviour. The new local endpoints (minting links, control state, the audit list) are unauthenticated like the rest of the dashboard, which is a known MVP limit. It stays bound to 127.0.0.1, uvicorn's default, and is never tunnelled.

**Demo data only.** The demo stack (API, gateway and agent) uses a separate `ghostwatch_demo` database, seeded with demo agents only. The dev database is never reachable through the tunnel.

## 3. Pause safety (change A)

**How a run opts in.** A run takes part only with `gw.execution(..., controllable=True)`; every other run behaves as in v1. A control thread polls `GET /executions/{id}/commands` every second. Pauses take effect at checkpoints: before a step, a tool call or an LLM call starts. A call that is already running is never interrupted.

| Situation | Steps, LLM calls, tools declared `side_effects=False` | Tools with side effects, including undeclared ones (`side_effects` defaults to True, so they fail closed) |
|---|---|---|
| Not paused | run | run |
| Pause requested, not yet at a checkpoint | run until the next checkpoint | run until the next checkpoint |
| Paused (SDK sent `control.paused`) | wait at the checkpoint | wait at the checkpoint |
| Pause lasts past `max_pause_s` (default 600) | continue, and emit `control.pause_expired` with reason `max_pause` | the step fails with `SideEffectBlocked` |
| Paused, and Ghostwatch unreachable for `unreachable_s` (default 30) | continue, and queue `control.pause_expired` with reason `ghostwatch_unreachable` | `SideEffectBlocked` |
| Ghostwatch is back and the run is still paused there | pause again at the next checkpoint | still blocked |
| SDK observes an explicit resume | run | run, and the block is lifted |
| Ghostwatch unreachable while not paused | run (as in v1) | run (as in v1). Known limit: a pause that never reached the SDK can't take effect. The UI shows "pause requested, not confirmed". |

- **`SideEffectBlocked`** is a new exception with `tool_name`, `reason` and `execution_id`. It is raised inside the tool's step, the same way the sandbox raises `SandboxRecordingMissing`, so the trace shows a failed step with error type `SideEffectBlocked`. The agent can catch it.
- **Evidence during an outage.** In v1 the transport gives up on a run after 5 failed sends and drops every later event. That would erase the blocked-tool evidence in exactly the outage being tested.
  - For controllable runs, the transport instead keeps retrying while Ghostwatch is unreachable: connection errors, 5xx and 429. It uses a capped backoff, stays inside the existing 10,000-event cap, and continues for as long as the process lives.
  - Any other rejection (4xx) still stops recording at once, as in v1, so a permanent error can't stall a run's events forever.
  - Non-controllable runs keep v1's behaviour.
  - Remaining gap: if the agent process exits during the outage, the queued evidence is lost, and the exception the agent got is the only record.
- **Pause time.** Each hold at a checkpoint is one segment.
  - It starts with `control.paused`. A hold that starts again after an outage sends `control.paused` again, with the same intervention id.
  - It ends with exactly one `control.resumed` or `control.pause_expired`. That event carries the segment's length.
  - `paused_ms` is the sum of the closed segments.
  - A pause cancelled by a resume before it took effect ends as `cancelled`. A command the run ended before confirming ends as `not_applied`.
- **README wording.** "Never blocks the agent" becomes "never blocks the agent unless you opt in with `controllable=True`. A pause then holds it at the next checkpoint, and tools with side effects stay blocked if the pause can't be resolved."
- **Tests.**
  - The pause expires: side-effect tools are blocked and the others continue.
  - The backend dies mid-pause: a real server subprocess is killed.
  - The backend comes back: the SDK pauses again, and the block holds until a resume.
  - A resume lifts the block.
  - A tool with no `side_effects` declared is blocked.
  - A resume that arrives before the pause took effect cancels it.
  - The existing SDK suite passes unchanged for non-controllable runs.

## 4. Other design points

- **One controller (change B).** Before leases exist (M2), a run has at most one active controller link. This is enforced by a partial unique index; a second one returns 409 `controller_link_exists`. The first person to join with a controller link claims it, and anyone else gets 409 `controller_link_claimed`. One link opened by two people is therefore never two controllers. The person who claimed it can reload or reopen the tab, because the cookie lasts until the link expires. There is one cookie per browser, though: opening a second link there gives up the first seat. To move control before M2, the owner revokes the link and mints a new one.
- **Commands are idempotent.** Every `POST /share/interventions` carries a `client_request_id`. A retry returns the original row instead of creating a second pause.
- **Two-sided evidence.** Every intervention row records who, when, the action, the state before and after, and the text. It becomes `confirmed` only when the SDK's own `control.*` event for it is ingested. That event lives in the run's event log, under the agent's own `seq`. Instructions also get a separate `read` once the agent's code calls `execution.instructions()`. The UI never claims an instruction was "applied".
- **The audit trail is a separate append-only table.** It does not live in `events`: a server-written event would collide with the SDK's next `seq`, and that event would be silently dropped.
- **Anomaly rules.**
  - **Sweeper:** while a run is `paused`, its command polls count as a sign of life. A paused agent whose process died is still timed out, `timeout_ms` after its last poll.
  - **`duration_spike`:** uses active time, `duration_ms − paused_ms`.
  - **Baselines:** leave out runs that had any intervention.
  - **Old runs:** non-controllable runs get identical results. The two rule ids move to `.v2`.
  - **Timing:** all three ship in M1 (J5), so the code never trails the v1.3 contract. Paused demo runs would otherwise skew the baselines.
- **Live stream.** The stream says "something changed" and doesn't carry the data. Every frame, the 15 s ping included, is a full snapshot of the cursors (last `seq`, control revision, last intervention, control state). The client refetches the trace when `last_seq` moves, and the control state and audit list when `control_revision` moves.
  - Polling `GET /share/hint` follows exactly the same path, so the polling fallback is the same code.
  - A frame missed during a reconnect costs nothing, so no `Last-Event-ID` is needed.
  - Postgres NOTIFY payloads stay tiny.

## 5. Tunnel: proposed, not yet tested

Nothing found in documentation confirms SSE through either candidate, so the choice stands only after the test in task J1.

| Option | For | Against |
|---|---|---|
| **Tailscale Funnel** (proposed first) | Free on every plan (Funnel is in beta). Stable `https://<machine>.<tailnet>.ts.net` URL. TLS ends on the host. | The free plan's terms need a check first: it is for non-commercial use. Enabling it publishes the machine and tailnet names in public certificate logs, and may add a `funnel` attribute to the tailnet policy. Bandwidth limits exist but aren't published. SSE is undocumented. |
| **ngrok free** (second) | One static domain. Sessions have no time limit. | 20,000 requests a month: polling fallback uses about 20 a minute per viewer, so roughly 16 viewer-hours. The first visit shows a click-through warning page, then a cookie skips it for 7 days. Needs an account and the ngrok agent download. SSE is undocumented. |
| Cloudflare Quick Tunnels | Free, no account. | Cloudflare documents that they don't carry SSE (the edge buffers `text/event-stream`). Polling still works through them. |
| Cloudflare named tunnel | Supports SSE. | Needs a domain on Cloudflare, which costs money. |

**J1 test** (a throwaway SSE server, not Ghostwatch, on 127.0.0.1):
1. Expose it through Funnel and read it from a device off the tailnet, such as a phone on mobile data. A curl from the host resolves the `ts.net` name to the tailnet address and never touches Funnel, so it proves nothing.
2. Measure:
   - the delay per event, and whether events arrive in batches;
   - whether the connection survives 15 minutes with 15-second heartbeats;
   - whether reconnects work.
3. Turn Funnel off afterwards.
4. If Funnel fails, repeat with ngrok.
5. Record the results in `backend/PROGRESS.md`, without machine or tailnet names.

**Later checks.** The frontend's forwarder hop (compression, buffering) is checked end to end in J8 and A7. The real backend is never tunnelled before the gateway and its route test exist.

## 6. Demo agent (change D)

- **Scenario:** a support agent with a refund tool (`side_effects=True`) and read-only lookup tools. It runs against fake local services only.
- **Scripted mode (backup):** generic, never matched to the demo's text. When the agent reaches a tool with side effects and has unread human instructions, it routes the action to a "needs human approval" step and quotes the instruction.
  - As built, it is stricter: after any instruction it leaves **every** later refund of the run for approval, because a script can't tell what the text covers.
- **Ollama mode:**
  - A 3–8B model is enough, for example a Qwen or Llama model of that size. It is a download of several GB, so it needs Jayden's yes first.
  - The agent calls Ollama locally, asking for JSON in a fixed schema (`action`, `reason`, `reply`), with temperature 0 and a fixed seed. Human instructions go into the model's context.
  - Each call is recorded as an `llm_call` step with the real model name and Ollama's real token counts. `cost_usd` stays null.
  - If Ollama is down or answers outside the schema, the agent falls back to scripted mode and records that it did.
  - It stays in `demo/`. It is not an investigation provider, and `LLM_PROVIDER` stays `rule_based`.
  - A check script runs the scenario N times, with and without an instruction, and reports how often the decision changed. It reports real counts, not claims.

## 7. Tasks and estimates

Effort is in working days. "J" tasks are Jayden's (backend, SDK, demo); "A" tasks are Adit's (frontend).

### M0: before feature code

| # | Jayden | Days | # | Adit | Days |
|---|---|---|---|---|---|
| J0.1 | Cut `multiplayer` from `main`; the branch rules in `CLAUDE.md`, `CONTRIBUTING.md` and `ci.yml`; protect `multiplayer` like `main` | 0.25 | A0.1 | Review the contract draft and the contract PR | 0.25 |
| J0.2 | PR into `multiplayer`: the finished backend, SDK and demo branches, with the new schemas and `fixture_map.py` entries. Green against contract v1.2 | 0.25 | A0.2a | One commit in the contract PR: `types.ts`, `fixture-types.ts`, the validator's prefixes and coverage table, labels and status codes for the new values, the run count in one e2e test, and retiring `build-fixtures.ts` | 0.25 |
| J0.3 | Contract PR `contract/multiplayer` into `multiplayer`, after J0.2: v1.3 text, fixtures and changelog, plus Adit's commit A0.2a and ours for `test_openapi.py` and `docs/API.md`. A one-off exception to "only `contract/`", agreed by both | 0.5 | A0.2b | Mock adapter for the share endpoints, with simulated state changes and a mock stream | 0.75 |
| | **M0 total** | **1.0** | | | **1.25** |

### M1: the thin slice, first locally, then through the tunnel

| # | Jayden | Days | # | Adit | Days |
|---|---|---|---|---|---|
| J1 | Tunnel test (section 5). Can run before M0 ends; needs Jayden's yes | 0.5 | A1 | Share dialog: mint viewer and controller links, copy, list, revoke, show 409s | 0.75 |
| J2 | Migrations 0002 and 0003: share links, participants, interventions, control columns on executions; downgrade tested | 0.5 | A2 | `/live` join page: token from the URL fragment, a name field labelled "not verified" | 0.5 |
| J3 | Links (mint, list, revoke), join with cookie, single-claim controller link, gateway app factory, route-sweep auth test | 1.75 | A3 | Share-only mode on port 3001, and the `/api/v1/share/*` forwarder (fixed upstream, streams bodies, copies Set-Cookie, `X-Forwarded-Proto` from `SHARE_PUBLIC_ORIGIN`) | 0.75 |
| J4 | Stream: NOTIFY after each ingest commit and each intervention, one LISTEN connection per gateway, `hello`/`changed`/`ping`/`end`/`revoked` frames, 15 s heartbeat | 1.25 | A4 | Live view: `EventSource`, refetch on a hint (throttled), reconnect after 35 s of silence, fall back to polling `/share/hint` with a Live/Polling badge; reuse the waterfall | 1.75 |
| J5 | Interventions (controller only, state machine, idempotency), SDK command poll, ingest of `control.*` events, all three §8 rule changes | 1.5 | A5 | Control bar: pause, resume, instruct. States come from confirmed evidence; instructions show sent, delivered, confirmed, read. Blocked steps are shown | 1.5 |
| J6 | SDK: controllable runs, checkpoints, change A, `instructions()`, `control.*` events, transport retries, the tests in section 3 | 2.5 | A6 | Audit timeline, both shared and local, each row linked to its confirming event in the raw events view; labels for the 5 new event types | 1.25 |
| J7 | Scripted demo agent; demo stack script (demo DB, API, gateway, share-only frontend, tunnel) | 1.0 | | | |
| J8 | End-to-end check through the tunnel with Adit, and fixes | 0.5 | A7 | Same check, with Jayden | 0.5 |
| | **M1 total** | **9.5** | | | **7.0** |

### M2: presence, leases, hand-off (a short contract change first)

| # | Jayden | Days | # | Adit | Days |
|---|---|---|---|---|---|
| J9 | Contract change: presence, leases, take control, hand off, request control, intervention evidence kind | 0.25 | A8 | Review it | 0.25 |
| J10 | Presence heartbeat and participant list | 0.5 | A9 | Presence avatars, names marked as not verified | 0.75 |
| J11 | Controller lease (30 s, renewed by heartbeat), take-over after it expires, hand-off, request and approve, give up. Replaces single-claim | 1.0 | A10 | Take, hand-off, request and give-up flows, lease countdown | 1.25 |
| J12 | Intervention facts in investigations | 0.5 | A11 | Intervention facts in the evidence view | 0.5 |
| | **M2 total** | **2.25** | | | **2.75** |

### M3: Ollama mode

| # | Jayden | Days | # | Adit | Days |
|---|---|---|---|---|---|
| J13 | Ollama mode, fallback, check script (section 6) | 1.5 | A12 | "Scripted" or "local model: name" label on the live view | 0.25 |
| J14 | Rehearsal with Adit | 0.5 | A13 | Rehearsal with Jayden | 0.5 |
| | **M3 total** | **2.0** | | | **0.75** |

### Totals and timeline

| | Jayden | Adit |
|---|---|---|
| M0 + M1 | 10.5 | 10 |
| M2 | 2.25 | 2.75 |
| M3 | 2.0 | 0.75 |
| **All** | **~14.75** | **~13.5** |

Adit's 10 days for M0 + M1 are Adit's own estimate. They are 1.75 more than the tasks above add up to, for the `/live`
layout split, a trace view without dashboard links, checking the stream through the forwarder, and narrow screens.

- **First:** M1 through the tunnel with the scripted agent. That is the first working demo.
- **Then:** M2 and M3. Jayden picks which comes first. M3 makes the demo more convincing, while M2 finishes the scope of
  the original idea.
- **If time runs short:** leave the tunnel for later and show M1 in two browsers on one computer. Don't cut the tests of
  section 3.

## 8. Things that still need a yes

1. **J1:** turning on a public tunnel, first with a throwaway server only. If Funnel doesn't work out, ngrok needs an
   account and a download.
2. **J13:** downloading a local model.
3. **Every merge into `multiplayer`:** a review from the other developer, as on `main`. Merging `multiplayer` into `main`
   needs both.

## 9. Known limits of this version

- **Identity:** names are self-declared. Anyone holding a link has its rights until it expires (24 h by default) or is revoked.
- **Pausing:**
  - A pause lands at the next checkpoint and doesn't interrupt a call that's already running.
  - A pause that never reached the SDK has no effect.
  - A pause can hold the agent right before a tool it has already decided to call. After a resume that call runs before the agent reads any instruction. The demo agent reads instructions right before it acts, which nearly closes the gap.
- **One seat per browser:** a controller who opens a second link in the same browser loses control.
- **Other runs:** a shared trace can mention the ids and statuses of the same agent's earlier runs. Share mode doesn't link to them. It has to go before anyone shares real runs.
- **Outage evidence:** evidence queued during an outage is lost if the agent process exits.
- **Hosting:** one computer hosts everything, and the tunnel URL is public while it is on.
- **Not in this version:**
  - real login;
  - public hosting;
  - a TypeScript SDK;
  - interrupting a call mid-flight;
  - replaying runs that had interventions.

## 10. Rules for the parts of M2 that aren't built yet

Jayden and Adit agreed on these on 2026-12-26 (#66). They were in the API contract; when it was dropped they moved here.
The types already exist in `backend/app/schemas/run_control.py` and `frontend/lib/api/types.ts`. Once a part is built, the
code and `docs/API.md` describe it: take it out here.

**Heartbeats from the page (A9).** The endpoint is built, the page doesn't use it yet. Send `POST /share/heartbeat` when the
page opens, every 10 s while it is visible, and at once when it becomes visible again, whether it streams or polls.

**Who has control (J11, A10).** A controller link gives the right to have control. One person at a time has it:
`RunControl.controller`. Only they can pause, resume, instruct, hand off and give up control. A run can have several
controller links, and several people can join with each, so `controller_link_exists` and `controller_link_claimed` go
away, and `ShareLink.claimed_by` is the first of several.

- **Getting it** adds a `ControlChange` row with one of these reasons:
  - `joined`: they joined with a controller link while nobody had control, and got a new seat by it. A browser that
    already had a seat on that link gets none by joining again: it has to ask ("Take control"). Otherwise somebody who
    gave up control would get it straight back by opening their link again.
  - `taken`: they asked for it while nobody had it, or while the controller was away.
  - `handed_off`: the controller gave it to them.
- **Giving it up** adds a `ControlChange` row with the reason `released`: `controller` is null and `previous_controller`
  is the person who gave it up. Afterwards nobody has control. Open requests are not granted by themselves: the next
  person who asks or newly joins gets it.
- **Names are not verified.** Control goes to a participant id, never to a name: "Sam" is whoever typed that name. So a
  page compares ids to find out whether its own person has control.
- **Being away does not end control.** The controller keeps it, and can go on using it when they come back, until somebody
  else takes it. `lease_remaining_ms` counts down the 30 s until others may.
- **Losing it without a successor.** `controller` becomes null when the controller's link is revoked or expires, or when
  their browser joins another link. Then the next person who asks or newly joins gets it.
- **Asking.** A request ends when that person gets control, when their link ends, when their browser joins another link or
  when the run ends. It changes nothing by itself: the controller hands control over, or ignores it. There is no
  "decline". Asking again changes nothing while the controller is here.
- **When the controller goes away,** a request that is already there isn't granted by itself, and `control_revision`
  doesn't move. A page sees it in the answer to its heartbeat, as `lease_remaining_ms: 0`, and can offer to take control
  again. The first person who asks from then on gets it.
- **The run doesn't notice.** A change of control leaves the control state, and every intervention already sent, as they
  are. A new controller can resume what somebody else paused. The SDK is not told. It is not an intervention either, so by
  itself it doesn't take the run out of the baseline.
- **What is recorded.** Every time somebody gets control, and every time somebody gives it up (`released`). Asking for it
  leaves no row, and neither does losing it without a successor in any other way. After such a loss, and after a
  `released` row, `previous_controller` is null in the next one. So `ControlChange.controller` becomes
  `ParticipantRef | null`, and `ControlChangeReason` gets `released`: J11 changes both types.
- **`control_revision`** also goes up when somebody gets, gives up, loses or asks for control. When the controller's or a
  requester's link expires, `RunControl` changes without a write, and an open stream reports it with its next frame, at
  most 15 s later.
- **After the run has ended,** `controller` stays whoever had control last, as long as their link is active, and
  `control_requests` is empty.
- **A page without heartbeats** can lose control 30 s after its last POST once a second person holds a controller link. So
  the page needs A9 and A10 before anybody adds one.
- **"Give up control" on the page (A10).** A button for the controller only. If the run is paused, say before they confirm
  that nobody can resume it until somebody takes control. If the answer is lost and the page sends it again, the second
  try gets `409 not_in_control`: refetch `/share/control` and show no error. Afterwards everybody with a controller link
  sees that nobody has control, and a "Take control" button. Build it last, in J11 and in A10, so that it can't hold up
  taking control, handing it over or asking for it.

| Endpoint | Body or query | Answer |
|---|---|---|
| `POST /share/control/request` 🎟️ | none | `200 RunControl`. Takes control if nobody has it or whoever has it is away. Otherwise it asks for it. The answer shows which: you are the `controller`, or you are in `control_requests`. If you already have control, nothing changes. Viewer: `403 forbidden`. Run over: `409 execution_already_terminal`. |
| `POST /share/control/hand-off` 🎟️ | `{participant_id}` | `200 RunControl`, with that person as the `controller`. Viewer: `403 forbidden`. Run over: `409 execution_already_terminal`. You don't have control: `409 not_in_control`. Nobody with that id joined this run: `404 not_found`. That person can't have control, because they are a viewer, their link has ended or their browser has joined another link: `409 conflict`. Handing it to yourself changes nothing. |
| `POST /share/control/release` 🎟️ | none | `200 RunControl`, with `controller` null. Viewer: `403 forbidden`. Run over: `409 execution_already_terminal`. You don't have control: `409 not_in_control`, with `details.controller`. |
| `GET /share/control/changes` 🎟️ | `limit`, `offset` | `Page<ControlChange>`, sorted by `ordinal` |
| `GET /executions/{execution_id}/control/changes` | `limit`, `offset` | The same for the dashboard; empty for ordinary runs |

`POST /share/interventions` then answers in this order: viewer, `403 forbidden`; run not controllable, `409
run_not_controllable`; run over, `409 execution_already_terminal`; you don't have control, `409 not_in_control`; not
allowed from the current state, `409 invalid_control_transition`. A repeated `client_request_id` gets its original row even
if control has moved on since. `409 not_in_control` says who has control in `details.controller`, a `ParticipantRef` or
null, so that the page can show it ("Sam has control"). A page refetches the list of changes when `control_revision` moves.

**Interventions in investigations (J12, A11).** The report has one fact for each intervention, oldest first, after the
other facts. With more than 10, only the last 10 get one, and `evidence_gaps` says how many were left out.

- The statement says who asked for what, that the name is not verified, and what became of it, for example: `"Priya" (name
  not verified) asked to pause the run. The agent confirmed it.`
- The evidence has kind `intervention`, the intervention's id as `ref_id`, and `status` as `field`. For an `instruct`,
  `excerpt` holds the first 500 characters of the text. The text never appears in the statement.
- Names and instructions are typed by people outside. The LLM gets them marked as data, never as instructions to it.
- These facts are context. No signature uses them, so an intervention never makes a root cause `confirmed`.

Sources:
- [Cloudflare: Quick Tunnels](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/)
- [Cloudflare Sandbox SDK: tunnels](https://developers.cloudflare.com/sandbox/sdk/api/tunnels/)
- [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel)
- [`tailscale funnel` CLI](https://tailscale.com/docs/reference/tailscale-cli/funnel)
- [Tailscale pricing](https://tailscale.com/pricing)
- [ngrok free plan limits](https://ngrok.com/docs/pricing-limits/free-plan-limits)
- [ngrok usage metrics](https://ngrok.com/docs/pricing-limits/how-ngrok-charges)
