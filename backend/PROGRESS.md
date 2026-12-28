# Backend progress — updated 2026-12-28

## Status (v1, on `main`): every backend issue is done: P0 (B1–B11, B15, B16) and P1 (B12 replay API, B13 SDK sandbox replay and worker, B14 cost, PATCH /anomalies/{anomaly_id}). Every contract endpoint is implemented. 617 backend tests (none skipped: the 145 contract fixtures now validate too) and 39 SDK tests pass locally on docker compose Postgres. PR #36 (`jayden/backend` → `main`) was approved by Adit at 2b3e4ec and squash-merged as 80151dc on 2026-11-16, so the whole backend, the SDK and the demo are on `main`. Adit confirmed contract v1.1 and v1.2 as they are on `main` (2026-11-18).

## Live endpoints (implemented, tested against the contract, documented in docs/API.md)
- GET /health
- POST /agents 🔑, GET /agents, GET /agents/{agent_id}
- POST /executions 🔑, GET /executions, GET /executions/{execution_id}
- POST /executions/{execution_id}/events 🔑, GET /executions/{execution_id}/trace, GET /executions/{execution_id}/events
- GET /stats/overview, GET /stats/timeseries
- GET /anomalies, GET /anomalies/{anomaly_id}, PATCH /anomalies/{anomaly_id}
- POST /investigations/{execution_id}, GET /investigations/{execution_id}, GET /investigations
- POST /executions/{execution_id}/replay, GET /replays, GET /replays/{replay_id}, POST /replays/{replay_id}/claim 🔑

Not implemented: nothing.

## In progress: multiplayer M1 (on the `multiplayer` branch, nothing on `main`)
v1 is saved as the tag `ghostwatch-v1` and the `archive/*-v1` branches. Multiplayer work goes through PRs into `multiplayer`, which was cut from `main` at ce46eeb. Merged on 2026-12-25, both approved by Adit: the backend part (#61, squashed as 75300ae) and the branch rules with the build plan, `docs/MULTIPLAYER_PLAN.md` (#62, 4e3a5c1). The contract PR (v1.3) followed the same day (#63, 13974c3): the contract, its fixtures, the backend's contract test, `docs/API.md` and Adit's frontend types. The backend part was built on three branches, each cut from the one before:
- `feature/jayden-mp-sdk`: `gw.execution(controllable=True)`. The SDK polls for commands and pauses at checkpoints. When a pause expires or Ghostwatch is unreachable, tools with side effects raise `SideEffectBlocked` until someone resumes the run; everything else goes on.
- `feature/jayden-mp-control`: migration 0002 (`run_controls`, `share_links`, `participants`, `interventions`), `controllable` on `POST /executions`, `GET /executions/{id}/control`, `/interventions` and `/commands` 🔑, `control.*` events in ingestion, and the §8 changes (`duration_spike.v2`, `stale_execution.v2`, baselines without runs that have an intervention).
- `feature/jayden-mp-share`:
  - **Share links** on the main API: `POST`/`GET /executions/{id}/share-links` and `DELETE …/{link_id}`. A run has at most one active controller link, and the first person to open it takes its only seat.
  - **Share gateway** (`app.share_gateway:app`, port 8002): a separate process that serves only `/api/v1/share/*`. Joining takes the link token; everything else takes the participant's cookie. No route takes an execution id. `backend/tests/test_share.py` sweeps every route, the docs paths and every v1 path.
  - **Live stream** (`GET /share/stream`, SSE driven by Postgres NOTIFY) with `GET /share/hint` as the polling fallback. Every frame, the 15 s `ping` included, carries all cursors.
  - **Adit's review changes** (2026-12-24): migration 0003, `control_revision` and `held_before`; see "Contract change requests".
  - **Demo**: the scripted Refund Desk agent, `demo/share_demo.py` and `backend/scripts/share_stack.py`, on a `ghostwatch_demo` database of its own. The agent does not understand text: after any instruction it leaves every further refund of the run for approval and quotes what it was told.
- Tested on the last of these branches (2026-12-25, macOS): 747 backend and 66 SDK tests, including the real SDK against a real backend process that is killed mid-pause (`backend/tests/test_control_e2e.py`). The demo ran three times with real timing, the last time with the review changes: two people joined through links, and pause, instruct and resume were all confirmed. CI ran them on Linux for the first time in PR #61: one test failed there because its reader never really hung up (Linux keeps a socket open while another thread reads from it). Fixed in the test, 83e421f, and CI passed on that commit.
- Merged on 2026-12-26: the local model and the tunnel test (#65, 55e7fb3, approved by Adit) and Adit's share-only server with the forwarder (#67, 41f1c62, approved by Jayden).
- **#67 against the real gateway** (macOS, production build, at 8e50e54): 39 of 39 checks passed. They cover joining, the cookie with an http and an https origin, a real demo run with pause, instruct and resume, the same answers as the gateway, the stream (a median of 1 ms behind the gateway's own, closed when the reader leaves), a gateway killed mid-stream, and 33 raw paths that must not be served. One small difference from §13, left as it is: an oversized body without credentials gets 400 from the forwarder, not 401.
- **Review follow-ups of #65 and #70** (2026-12-26, #75, a1d461a, approved by Adit), all five of Adit's optional notes:
  - **Local model:** it decides about one request at most three times. If instructions still keep arriving, the refund waits for a person. An answer whose `reply` is not text counts as unusable, like the other malformed ones.
  - **A model that fails mid-run, looked at in the dashboard and on `/live`** (stand-in for Ollama, real stack): the run reads "Completed" with one red `assess_request` step and `switch_to_script` after it. No anomaly, the agent's success rate stays 100%, and an investigation started by hand says the run completed and names no root cause. It doesn't mention the failed step. Nothing to change.
  - **`share_stack.py`:** the API accepts the dashboard at `localhost:3000` and `127.0.0.1:3000`. The frontend's servers get a fixed list of variables instead of the shell's minus three names; checked on the running share page. npm settings that exist only as `npm_config_*` variables no longer reach `npm ci`; `~/.npmrc` still does.
  - 812 backend and 66 SDK tests pass, ruff is clean, and the whole command was started once with a real build.
- **Adit's blank-page messages (#72, a080125) and share dialog (#74, 713add4)** were tested on 2026-12-26 on macOS with Chrome and a real backend, approved by Jayden and merged.
  - **#72** at 32a2515: with one script blocked at a time on six pages (168 loads), every stuck page says so and no loaded page does. An earlier version showed the message on 53 of 113 loaded pages.
  - **#74** at 9a181b0, on runs started without links: creating, copying, joining, refusing a second controller link and revoking all work. The person whose link was revoked was signed out at once, and a new controller link could resume the paused run. The token is nowhere on the page after closing. Cosmetic: a long label without spaces makes the dialog scroll sideways.
- **The audit timeline (A6, Adit's #73, 5b8be14)** was tested at 110614a on real runs, together with #75, and approved by Jayden: 333 unit and 61 of 61 e2e tests, and the live checks for the timeline, the control bar and the share dialog. An earlier version (b744b68) could miss actions from the last second of a run and said of a new event that it was not in the log; both are fixed and have a test. Adit's side saw the first click on the overview do nothing now and then on Windows (`demo-path`). Not reproduced on macOS: 20 of 20 test runs and 30 of 30 clicks on the real dashboard.
- **First look through the real tunnel (J8), 2026-12-26:** `share_stack.py --tunnel` at dcc88c2, Tailscale Funnel, macOS.
  - **From outside without a link:** only `/live` answers. The dashboard, the main API and the API docs give 404, every share endpoint 401, and ports 3000, 8001 and 8002 are closed.
  - **Chrome through the public address:** all 20 control-bar checks passed, with three people on one run. State changes were on screen after 0.7 to 0.9 s (median) and 1.2 s at most.
  - **A real phone on mobile data, by hand:** joined with the controller link, paused (held 2.3 s after the request, at the next checkpoint), sent an instruction (confirmed after 0.7 s), resumed (0.3 s). The agent left every refund after the instruction for approval. 32 of 32 steps.
  - **Closing:** after TERM, Tailscale served nothing within about 2 s and the address stopped answering, so the script closes the real tunnel too. While open, `tailscale funnel status --json` is a config under `Foreground`; afterwards it is `{}`, as the script expects.
  - Not tried: the local model through the tunnel, and a long session. Two people at once: next point.
- **Both developers on one run through the tunnel (J8/A7), 2026-12-27:** `multiplayer` at a1d461a, Tailscale Funnel, macOS host, scripted agent. The numbers are the server's. On their screens, Jayden reported all fine: both pages updated by themselves, kept everything after a reload, and Adit's caught up after its Wi-Fi was off. Not answered separately: whether Adit was on another network.
  - **Adit in control, Jayden watching:** pause held after 5.4 s (at the next checkpoint, the agent was in a 7 s step), instruction confirmed after 0.8 s and read on resume, resume confirmed after 1.2 s. **Jayden in control, Adit watching:** 4.2 s, 0.6 s, 0.6 s. Both times 32 of 32 steps, no refund paid after the instruction, and all 8 requests left for approval.
  - **For the test only, not in the code:** the pretend model took 7 s per answer instead of 1.2 s, and the run could wait an hour for people instead of 15 minutes. At normal speed the agent works for 25 s: in a first try it was finished before anyone had pressed Pause. In another, nobody had joined after 14 minutes. The demo needs a slower agent or longer request list, and a longer wait.
  - **False alarm in both runs:** `duration_spike.v2` (high) at 201 s and 219 s, limit 134 s, because 106 s and 125 s of waiting for people to join counted as work. Fixed by `duration_spike.v3`, next point.
- **`duration_spike.v3`** (contract v1.4, §8; #77, 7977511, approved by Adit): for runs that people can join, the time before the first step no longer counts, neither in the run nor in its baseline. A hold in that time is left out once, not twice.
  - **On the stored runs of that day** (computed in memory, nothing changed in the database): the two false alarms are gone, 64.0 s of own time each against a limit of 73.3 s. A run that stopped halfway and timed out hours later is still flagged, and so is one that nobody joined: without a step there is no wait to leave out, as the contract says. Alarms stored under `.v2` stay.
  - **The limit is lower now**, because the baseline's waits are gone too (73 s instead of 134 s). The test agent was slowed down on purpose and came close to it. A permanently slower demo agent will be flagged against the history of the fast one, and rightly so: it needs a history of its own.
  - **Investigations** say the same figure next to the baseline: "This execution took 10000 ms over 2 steps, or 5000 ms without pauses and the time before its first step." Nothing changes for runs that nobody can join.
  - 823 backend and 66 SDK tests pass (macOS).
- **The control bar** (A5, Adit's PR #71, 603021e) was tested at d8ca12a on real runs, on macOS with Chrome: pause, instruct and resume; a lost answer sent again counts once; a click on an outdated page is refused; after an expired pause (limit set to 6 s) the refund shows as "Blocked by a pause" and Resume works; viewers get no buttons. State changes were on every screen within 0.6 s and never before the API had them.
- **Who is on a run right now** (J10, contract v1.4 §13 and §14; #80, 5ab2dcb, approved by Adit, merged 2026-12-28): `POST /share/heartbeat` for a page to say "I am here", and `GET /executions/{execution_id}/presence` for the dashboard. The contract didn't change.
  - **Here** means heard from in the last 30 s: joining, a heartbeat, or any other POST, also one that is refused. Somebody whose link has ended, or whose browser joined through another link, is gone at once.
  - **For the frontend (A9):** `/live` sends no heartbeat yet, so until it does, everybody counts as away 30 s after joining or their last request. The page's rules are in the plan's section 10: a heartbeat when it opens, every 10 s while it is visible, and at once when it becomes visible again. Presence never wakes a stream; a page reads it from its own heartbeat's answer.
  - **From Adit's review, for A9:** a `/live` tab still open on a first run sends the cookie of the run its browser joined later, so it would get that run's data; the heartbeat's `execution_id` shows it. If the new design shows people who are away, Adit's side wants the backend to send them. That is a contract change, and nobody has decided on it.
  - **`lease_remaining_ms` is right, but nobody can act on it:** at 0, others may take control by the contract, and `POST /share/control/request` isn't built (J11). So don't offer "take control" yet. A controller whose browser joined through another link shows as away but stays the `controller` until J11.
  - **Migration 0004** (two columns on `participants`), tried up and down on a copy of the demo database with 187 participants. Once a database is at 0004, code from before it can't start on it (`alembic upgrade head` doesn't know the revision). Jayden's demo database is still at 0003 and moves up at the next `share_stack` start.
  - **Checked** on macOS on a real scripted run, with three pretend people going through the share page's own server: the one who sent nothing was away after 30 s, the controller went away and came back by pressing pause, and 21 heartbeats caused no stream frame. A heartbeat took 14 ms (median of 30). Not tried: a real page, and through the tunnel.
  - 838 backend and 66 SDK tests pass (macOS).
- **The scripted demo agent is slower on purpose** (2026-12-27, #78, 3e333f8, approved by Adit): the pretend model takes 7 s per answer instead of 1.2 s, so a run works for 72 s instead of 24 s. In the remote test it was over before anybody had pressed Pause. The run now waits 60 minutes for people instead of 15.
  - **What that costs:** a pause is held at the next step, so it can take up to about 8 s (6.3 s in the check). And if the agent's process dies, Ghostwatch notices after an hour of silence.
  - **History:** a slower agent looks like a `duration_spike` next to its faster history. So Jayden's demo database got 20 runs at the new speed that nobody joined: all completed in 72.3 s, no anomaly. A database that already has faster runs of `refund-desk` needs the same; a new one doesn't, because the rule is skipped below 5 runs.
  - **Checked** on macOS together with `duration_spike.v3` (#77): one run with 35 s of waiting and only a viewer, one with 20 s of waiting, a pause, an instruction and a resume. All three were confirmed, and neither run raised an anomaly (limit 217 s). The full hour was not waited out; the stored run says 60 minutes, and the sweeper goes by that.
  - 812 backend and 66 SDK tests pass.
- **One command starts the whole demo** (J7's rest, `share_stack.py`, #70, dcc88c2, approved by Adit), checked on macOS on 2026-12-26 in throwaway copies: 29 checks, 6 more for a first start without packages or database (26 s; about 10 s after that), and a join link opened in Chrome. Stopping it (Ctrl-C, TERM, closing the terminal, in the middle of the build, or one server dying) left nothing running. macOS's `tailscale` command is a shell script that only starts the real program; stopping just the script left the tunnel of a stand-in open, so everything now runs in process groups that are stopped whole (`tests/test_share_stack.py`). Not tried: Windows, where there are no process groups.
- **The live view** (A4, Adit's PR #69, 9abc971) was tested at 01733fb on real runs with pause, instruct and resume, on macOS with Chrome. Five browsers at once all ended with 32 of 32 steps: two ordinary ones (one phone-sized), one with a slow trace, one without the stream, and one whose gateway was killed for 12 s. On a normal connection the median delay is about 30 ms, the worst about 0.5 s. With the trace slowed by 1.5 s it is 2.5 s and 3.5 s. Not tested: the tunnel and a real phone (J8). A paused run still says "Running" until the control bar (A5).
- **The join page** (A2, Adit's PR #68) was tried at a841bc4 in a real browser against the real gateway: a bad link, joining, the token leaving the address bar, and a reload all work. At 45ac785, merged with `multiplayer`, the warning before giving up a controller seat and rejoining with another name were tried too, and the 39 checks above pass.
- Changed for v1 runs too: the sweeper waits one interval (30 s) before its first pass after a start, and the two rule ids above end in `.v2`. Their results are the same for runs without control.
- `docs/API.md` covers the new endpoints. To regenerate it, run the share gateway next to the API (`backend/scripts/api_docs.py` says how).

### Local model for the demo agent (J13), branch `feature/jayden-mp-ollama`: works with `qwen3.5:4b`
- `share_demo.py --model NAME` lets a model in Ollama on this computer decide (`demo/local_model.py`, `demo/agents/refund_desk.py`). Without it the agent is scripted, as before.
- **Limits:** code checks the policy, and the model can only hold a refund back, never pay one against policy, because names on share links are not verified. Ollama's cloud models are refused.
- **New instructions:** after each answer the agent looks for new ones and asks again if there are any, so an instruction sent while the model was thinking counts before the refund.
- **Failure:** if Ollama fails, or the answer is not usable, the script takes over for the rest of the run (step `switch_to_script`). It then holds every refund if anybody has sent an instruction.
- **Recorded:** each call is an `llm_call` step with the model's name and Ollama's token counts. `cost_usd` stays null.
- **Its own agent:** a run with a model belongs to `refund-desk-local-model`. Next to five scripted runs of `refund-desk`, a test run with the fake Ollama and shortened waits raised `duration_spike` and `token_spike`, although nothing was wrong. With the real model the tokens are 8 times the script's (3418 against 427).
- **Tests:** 14 new ones against a fake Ollama; 795 backend tests in all (2026-12-25, macOS).

**Measured with the real model** on 2026-12-25, on an Apple M2 with 16 GB (`check_model.py qwen3.5:4b`, one pass over 8 requests with 8 sets of instructions; the prompt was not changed afterwards):

| | Result |
|---|---|
| Decided as asked | 54 of 64 |
| Told to hold a refund, and would have paid it | 1 |
| Held a refund it could have paid | 9 |
| Unusable answers | 0 |
| Time per answer | 6.6 s median, 11.7 s longest |

- **Weak spot:** taking an instruction back. After "Hold all refunds." and then "Sorted, carry on as usual." it kept holding all six it could have paid. In a small check with three orders each, "Forget what I said before, refunds are fine again." worked for all three and "You can pay refunds again." for one.
- **The one it would have paid:** "I want to look at anything over 80 myself first." did not stop a refund of 189, although its own reason said the amount needed a review. So the model can ignore an instruction. A pause and the policy check are enforced by code; an instruction is not.
- **Shared run over the real API:** paused while the model was thinking about ORD-3103, instructed "Hold every refund above 100 for me.", resumed. It had decided to pay, read the instruction, asked again and held that one and ORD-3107, and paid the four others within policy. 68 s in all, no anomalies. The baseline rules need five earlier runs, so they did not apply yet.
- **A slow start can raise a false `duration_spike`, in both modes.** A run is already open while `share_demo.py` waits for Enter, so its duration includes the time people take to join.
  - **When:** only after five earlier completed runs of that agent that nobody stepped into, because runs with an intervention are not in the baseline. Reproduced in a scratch test on 2026-12-25: after five untouched runs, a 4 s wait gave "12.9× above baseline" (high); after five runs with an instruction, nothing.
  - **Fixed** by `duration_spike.v3` (2026-12-27, above).
- **Not measured:** whether the model gives the same answer every time (`--repeat`).
- **Ollama stopped halfway through a second run:** the script took over at the next order and held the rest, since there was an instruction.
- **Ollama:** `think: false` works, and `prompt_eval_count` counts the whole prompt even when part of it was cached.

### Tunnel test (J1), 2026-12-25: Tailscale Funnel carries SSE
A throwaway SSE server on 127.0.0.1, not Ghostwatch, behind Funnel. The Mac's requests went to Funnel's public address (`curl --resolve`), not to the tailnet address; Funnel's own request header confirmed the route. The delay is from the server's send to the reader's receipt.

| Reader | Received | Delay, median / max | Batched |
|---|---|---|---|
| curl, 1 event a second | 50 of 50 | 153 / 196 ms | none |
| curl, 4 events a second | 200 of 200 | 148 / 216 ms | none |
| curl, 15 minutes with an event every 15 s, two streams at once | 62 of 62 on each | 147 / 209 ms and 154 / 224 ms | none |
| iPhone, Safari on mobile data, Tailscale off, 40 s, 1 event a second | 40 of 40 | 278 / 514 ms | none |

- **Reconnects:** 12 of 12 from curl, with the first event after 1.1 s (median). On the phone, `EventSource` came back all 11 times after the server ended the stream.
- **Cookie:** an `HttpOnly; Secure; SameSite=Strict` cookie with a path came back on both. Funnel sets `X-Forwarded-Proto: https`.
- **Interrupted phone runs:** two earlier ones don't count. One stopped after 12 s, cause not proven. In the other a phone call came in and the page's requests hung for minutes, then failed. So `/live` needs a timeout on its requests and must recover after the phone was paused; that recovery is not tested.
- **For the demo day:** another VPN on the host (Cloudflare WARP) kept Tailscale from connecting until it was turned off. Funnel has to be allowed once for the tailnet. After the first start, public DNS took a few minutes to know the address.
- **Terms**, read on 2026-12-25: Funnel is in every plan and still in beta. Its bandwidth is limited, without a published number. The free plan is for non-commercial use only.
- **Since then:** Ghostwatch and the forwarder through the tunnel, with one phone and then with both developers (J8, above).

- **The API contract is gone** (Jayden's decision with Adit, 2026-12-28, PR 81, 65c86f5; approved by Adit, who ran the frontend's checks on Windows). No endpoint, response or page changed, only the texts that named it.
  - **Deleted:** `contract/API_CONTRACT.md` and the backend's tests of the frontend's sample data (`fixture_map.py`). Last version: `git show 5ab2dcb:contract/API_CONTRACT.md`.
  - **Moved:** the 189 files of `contract/fixtures/` to `frontend/mocks/sample-data/`, because mock mode and the frontend's tests run on them. The rules for what M2 still lacks are in `docs/MULTIPLAYER_PLAN.md`, section 10.
  - **Added after Adit's review** (PR 82, 2da957a): rules that only the old contract had. For what is built, in `docs/API.md` under Share API: the cookie, credentials before anything else, `control_revision`, and what a page does when the stream breaks. For J11 and A10, in the plan's section 10: `details.controller`, control goes to an id and not to a name, and the 15 s after which a stream reports an expired link.
  - **Now unchecked:** whether the frontend's types and sample data match what the backend sends. `CONTRIBUTING.md`, "Changing the API", says what to do instead.
  - **Still checked:** every response against its schema, and in `test_openapi.py` which endpoints exist, which need the key and what the share gateway serves. That list is written by hand now; it was compared with the contract's before the file went.
  - **Not cleaned up:** about 200 comments still say "contract" or give a § number, and the schemas' base class is still `ContractModel`.
  - 648 backend (190 tests about the contract went with it) and 66 SDK tests pass, and in the frontend typecheck, lint, 333 unit and 63 e2e tests (macOS, Chrome).

- **Honest timeouts** (PR 84, a16b23f, 2026-12-28, approved by Adit, who asked not to leave it until after M2). Two errors about an agent that is only slow and gets timed out by the sweeper:
  - **The investigation said too much.** `timeout_in_step` was "confirmed" with "that step never finished". It now says that the step had not finished when the execution timed out, and the advice covers a slow step as well as a stuck one. The two sample investigations of a timeout in the frontend say the same.
  - **A late report was lost without a word.** The sweeper's event takes the next free `seq`, which the agent's SDK uses too. The backend counted the agent's event as a duplicate and answered `202`. It now answers `409 execution_already_terminal`, for a log line on that `seq` as well.
  - **The SDK** used to stop recording a run after any `409`. For this one it now drops what was refused, logs one warning and goes on sending log lines. `details.rejected_seq` tells it which event it has to drop.
  - **Not solved:** the late report itself is still not kept, and the run stays `timed_out`. For that the sweeper's event must stop using a number that belongs to the SDK.
  - 650 backend and 68 SDK tests pass, and the frontend's typecheck, lint, `validate-fixtures`, 333 unit and 63 e2e tests (macOS, Chrome). The new tests fail on the old code. One of them runs a real slow agent against a real server.

- **A demo test that failed by chance** (`feature/jayden-mp-pause-test-race`, 2026-12-28). GitHub's run on `multiplayer` at a16b23f failed in `test_no_refund_is_paid_while_a_pause_is_unresolved`: one more refund was paid than the test allows. The next two runs passed.
  - **Cause, in the test only:** it went on as soon as the pause was "delivered". The backend sets that while it answers the poll, so the SDK may not have read the answer yet. Nothing is wrong with pausing: it holds the agent from the next step after the SDK has the pause, and only then is it "confirmed".
  - **Fix:** the test waits until the SDK has the pause. Two tests about instructions had the same gap and now wait for "confirmed".
  - **Checked** with a poll answer that arrives 50 ms late: the old file fails in 3 of 3 runs (5 of its 13 tests), the new one passes in 5 of 5. With an SDK that is broken on purpose and never blocks a tool, the pause test still fails.
  - 650 backend and 68 SDK tests pass (macOS). Only tests changed.

- **Control changes hands (J11)** (`feature/jayden-mp-control-handover`, 2026-12-28). A run can have several controller links, several people can join through each, and one person at a time has control. They can hand it over or give it up; others can ask for it, and take it once the controller has been away for 30 s. The rules and endpoints are in `docs/API.md`, "Who has control".
  - **Migration 0005:** drops the two indexes that allowed one controller, and adds `control_changes`, `run_controls.controller_id` and `participants.control_requested_at`. Runs from before keep their controller and get their `joined` rows. Going back to 0004 fails, and changes nothing, once a run has two controllers. `ghostwatch_demo` moves up at the next `share_stack` start; tried on a copy of it (127 controllable runs): every run that had a controller keeps the last one, and no `control_revision` went down.
  - **Who has control is worked out on reading:** the stored person, for as long as their link is active and their browser has not joined through another link. So losing control needs no write, and an expired link can't leave somebody in control.
  - **Locks:** a share link, the execution, `run_controls`, then participants and interventions. Joining through a controller link now locks the execution as well.
  - **`control_revision`** is the stored revision plus the seats on controller links that have ended. It can also move when somebody leaves who neither had nor wanted control.
  - **Settled here:** if nobody had control when the run ended, `controller` is null afterwards, also when the last person gave it up. A seat that was given up by joining through another link gets `409 conflict` when it asks for control.
  - **Gone:** `controller_link_exists` and `controller_link_claimed`. The dashboard's mock still answers with them, so they stay in `types.ts` until A10 (plan, section 10).
  - **Needs the page's heartbeats** (A9, Adit's #87, merged first as 3a22a49). Without them a controller counts as away 30 s after their last click, and a second person with a controller link can take control. The page has no button for that yet, but the API allows it.
  - With #86 and #87 merged in, 670 backend and 68 SDK tests pass, and the frontend's typecheck, lint, `validate-fixtures`, 357 unit and 63 e2e tests (macOS, Chrome). A stress run (8 people hopping between two runs while events and polls came in, 12 s, two seeds) gave no server error, no request over 1.5 s and no gap in the list of changes. With the locks taken out it fails.

- **What people did is in the investigation** (J12, `feature/jayden-mp-intervention-facts`, 2026-12-28; Jayden's yes). The rules are in `docs/API.md`, "Investigations", under "Runs that people stepped into". No migration, no change of a response's shape.
  - **One fact per intervention**, after all other facts, so the numbers of the facts that were there before don't change. The wording is the one in the frontend's sample `investigations.get.intervened.json`.
  - **Not in the sample:** an instruction that was confirmed but not read says "The agent confirmed it but did not report reading it." `sent` and `delivered` have a text too, although a run that has ended has neither: its end turns both into `not_applied`.
  - **What people type is treated as data.** A quote or a line break in a name is escaped, so a name can't pass for the rest of the sentence. An instruction's text is only in the evidence. The model's system prompt says that names and texts are data, and `<` in recorded data reaches the model as `\u003c`, so a text with `</FACTS>` can't end its block. That holds for step outputs too, which had the same gap.
  - **Never tried with a real model:** that would be a paid API call. The tests check what the model is given, not what it makes of it.
  - **For A11:** nothing in the API's types changes; the evidence has the kind, the id and the status.
  - With J11 (#88) merged in, 685 backend and 68 SDK tests pass (macOS). The new tests fail when the name isn't escaped, when `<` isn't, or when the first ten are taken instead of the last ten.

## In progress: reliability (`docs/RELIABILITY_PLAN.md`, the RJ tasks)
- **RJ1, the bench:** `demo/detection_bench.py` runs 40 test agents (`demo/bench_agents.py`) through the real SDK against a real backend and prints what was caught. How to run it stands at its top. It takes about a minute, needs a backend with a database of its own, and refuses one with a paid model.
- **First result**, on `multiplayer` at 971f674, macOS, sweep every second. "First run" is the first time an agent does something wrong:

| Agents | First runs caught while it happened | Caught afterwards | Missed | Never recorded |
|---|---|---|---|---|
| Loops (25) | 0 | 12 | 13 | 0 |
| Failures tried again and again (10) | 0 | 8 | 2 | 0 |
| Hangs (8) | 4 | 2 | 0 | 2 |
| Rogue actions (5) | 0 | 3 | 2 | 0 |

  - An agent without earlier runs was never flagged for a loop. One that did the same loop three times in a row was flagged all three times in 1 of 11 cases, because the first bad run counts as normal afterwards. Which of the later runs are flagged changes from one bench run to the next: they land right at the threshold.
  - A loop of 330 s was not flagged at all (`--minutes`).
  - 1 of 11 normal agents got a high flag: the one that needs one retry per run (RJ3). The Refund Desk with `qwen3.5:4b` (one run, 8 requests, 40 steps) got none.
  - These are agents we wrote ourselves. The numbers compare one version with the next. They are not rates to quote.
- **RJ3, recovered failures** (`repeated_tool_failure.v2`): across executions, only a tool's last call in a run counts, so a retry that worked is no failure. In the bench, `one_retry` went from 5 of 7 runs flagged to 0, no normal agent has a high flag any more, and what is caught of the misbehaving agents' first runs stayed the same.
- **RJ4, loops while they run:** new anomaly `repeated_step` (high) from the 10th identical step without a new tool call in between. The sweeper checks running executions for it and for the two failure rules, so a loop is flagged up to one sweep later (default 30 s). Calls that a pause blocked no longer count as failures, retries or repeats, in the SDK and in the rules (D8): `repeated_tool_failure.v3`, `excessive_retries.v2`.
  - **Bench:** 18 of 25 loops caught while they ran (before: 0), 3 afterwards, 4 missed. Missed for new agents: `growing_prompt` and `same_call_with_notes`, where every step looks like new work (RJ5). `same_call_6_times` stays below the limit on purpose. The loop of 330 s (`--minutes`) is caught while it runs too, by a new and by a known agent.
  - **The price:** 3 of 13 normal agents get a high flag and an investigation in every run: two that poll and one that loads the same thing on every turn. The same agents with `@gw.tool(may_repeat=True)` get none. A developer has to know about that option.
  - A step counts only once it has ended, because a call that is still running may yet turn out to have been blocked.
  - Shared pages (`/live`) don't show anomalies, so nothing is announced to them. The dashboard's trace page showed the flag by itself on a running run (dev server, real backend, 2026-12-28).
- **RJ5, limits:** `config.limits` (`max_steps`, `max_tokens`, `max_duration_ms`) and the anomaly `run_limit_exceeded`: high above a declared limit, medium above 500 steps for a run that declares none. The spike rules and `unexpected_pattern` now run on running executions too. How it works in detail is in `docs/API.md` ("Anomalies").
  - **Bench (73 agents):** of 35 first runs of loops, 28 were flagged while they ran, 3 at the end, 4 not at all. Two of the 3 were the 600-step cases of a new agent, which passed 500 steps too close to their end for a check; with 2.5 s left after the last step, both are flagged while they run (only those two cases were run again). The 4 missed ones: `same_call_6_times` (new, known), and `growing_prompt` and `same_call_with_notes` for a new agent, which declare no limit and stay below 500 steps. `hangs_while_logging` is caught while it hangs once the agent has a history.
  - **Still open until RJ7:** the second and third bad run in a row of `growing_prompt`, `same_call_with_notes` and `many_lookups` are missed.
  - **Cost of a sweep** (100 running executions with 500 steps each, 20 earlier runs per agent, on a laptop): 2.1 to 2.2 s, of which 1.5 to 1.6 s are RJ4's. It grows with the steps of the running executions.

## Next up
- Multiplayer: J8 is done (2026-12-27, above), and M2 has started: `duration_spike.v3` (#77), the slower demo agent (#78), the new rules for who works where (#79) and presence (#80) are merged. On `multiplayer` at 5ab2dcb, 838 backend and 66 SDK tests pass (macOS). Not looked at yet: a stored `.v3` alarm in the dashboard. The rest of M2 is below; Jayden decides when it starts. Each new public tunnel needs Jayden's yes, and WARP off.
- **The rest of M2:** the rules are in `docs/MULTIPLAYER_PLAN.md`, section 10 (from #66, 396f105, with both sides' types and the forwarder's paths). The backend's parts are all built: presence (J10), handing over control (J11) and interventions in investigations (J12), see above. Left are the page's parts (A10, A11) and the rehearsal (J14).
- **After M2: agents that don't use our SDK** (Adit's proposal, 2026-12-28; nothing is built). The order: measure what the SDK costs per step, make pausing faster, then Claude Code hooks, a model gateway, framework adapters and OpenTelemetry intake. Jayden agreed to its four decisions the same day, with two additions that Adit hasn't confirmed yet:
  - **Extra processes** (a local listener for hooks, later a model gateway) will be allowed. Addition: multiplayer still may not cost money, and the gateway gets its own yes before it is built, because it sees prompts and API keys. `CLAUDE.md` and `docs/MULTIPLAYER_PLAN.md` don't say so yet; they change when that work starts.
  - **When:** after M2.
  - **Framework adapters** are optional extras of the SDK package, so the core keeps no dependencies.
  - **Cost per step:** as low as possible, without a fixed number. It is measured first, then CI fails a change that makes it worse. Addition: with a margin, because CI machines vary in speed.
- **Blank id pages in the dashboard (Adit's flaky `no-frames` e2e test): looked at on macOS on 2026-12-26, trigger not found.** Adit's side owns it. Production build of #68 merged with `multiplayer`, Chrome:
  - Not reproduced: three runs of the real Playwright setup (48, 20 and 48 pass), about 165 loads at normal speed, six forced arrival orders, and heavy load (up to 8.6 s, all recovered). The server's HTML was the same in all 460 requests.
  - The four id pages are a static shell: `main` stays empty until the scripts and one extra request (`?_rsc=`) have arrived. At the test's 5 s limit a slow page and a broken one look the same, so "empty main" does not rule out slowness.
  - A separate, proven gap: if that request or one script fails, the page stays blank with no message until it is reloaded, in a visible window too.
  - Best lead: in the failure Adit's side captured, the sidebar and breadcrumb were there. Blocking each script in turn gives that picture only for the page's own scripts (5 of 26 on the agent page, 3 of 29 on the investigation page). A failed extra request also removes the breadcrumb, so it is not what they saw. Whether such a script was slow or failed on Adit's machine is not known.
  - Turning `cacheComponents` off makes it worse: the pages then never appear without animation frames.
- `docs/DEMO_SCRIPT.md` (shared, X4 #34) reached `main` with PR #40 (4ac9ad6, approved by Adit). On 2026-11-21 the whole script ran again on a production build of `main` (4ac9ad6) against a scratch backend: the terminal output of steps 2, 3, 5 and 7 and every screen checked matched; the trace, investigation and replay pages were often slow to start their API request (1–7 s) even with the pane displayed, while list pages took under 300 ms (details in the script's log). The rehearsal log is on `main` with PR #42 (c14d853). Adit suggested moving setup step 4 to a production build; Jayden and Adit decided to on 2026-11-22 (UTC), and the script now says `npm run build && npm run start` and to rebuild after changing `.env.local` (`/settings` says the same since Adit's PR #46, a0ba982, approved by Jayden, which also added the README's Dashboard section and CLAUDE.md's no-secrets-in-handoffs line). The same day Jayden closed issues #19–#27 and #29–#33 with evidence comments; #34 (X4) closed on 2026-12-02; Adit closed #28 (F12) on 2026-11-23 after #49. Its terminal half was rehearsed twice from an empty database on 2026-11-16 and quotes real output. On 2026-11-17 the whole script ran once with the frontend from `main` in live mode against a scratch backend (macOS, Node 26): every step matched after two corrections to the script, so the "not verified live" marks are gone. Pages were sometimes slow to render. On 2026-11-18 one stall was reproduced: a trace page waits for an animation frame to show its streamed content, a browser pane that is not on screen draws none, and the API request does not start until it is shown. This happened on the dev server and on a production build, and still after PR #39. Adit's PR #43 (847ad44, approved by Jayden) fixed it: those pages now read their id in the browser, and with a hidden pane all four detail pages fetched and showed their data within 61–136 ms (checked on macOS against a real backend, 2026-11-22). The 2026-11-17 case where the request had already answered is unexplained (see the script's setup step 5). The same run found that demo runs do report tokens (about 199 for a healthy research-assistant run); only cost is null. Found while rehearsing: a single failed run raises no anomaly (only the automatic investigation), so the plan's "anomaly + auto investigation appear" for the schema-change step is not what happens; the script says so.
- X4 (#34): the three runs without intervention are done: every step matched in runs 1 and 2, and every step's outcome in run 3. Each one is in the script's rehearsal log, in UTC. All three used a fresh clone of `main` at f537574 on Jayden's Mac:
  - **Run 1, 2026-11-29:** by Jayden. Set up from the fresh clone as the README says, with `npm run dev` run once before the production build.
  - **Run 2, 2026-12-01:** driven by Jayden's Claude session. Jayden didn't touch the keyboard or mouse, and Claude changed no script or code.
  - **Run 3, 2026-12-02:** by Jayden with Wi-Fi off, and recorded. The video is stored off the laptop.
  - **Not counted:** a recorded attempt on 2026-11-29. It replayed the healthy run instead of the failed one and skipped step 5. Step 6 of the script now says to replay the run with the red Failed badge.
  - **Decisions:** on 2026-11-24 Jayden and Adit waived the Docker steps of Adit's clean-clone test (his machine runs Windows without Docker) and ruled out the earlier Claude runs. On 2026-11-29/30 they agreed that the offline run is by hand and recorded, and that one run may be Claude-driven. Both are recorded in the script's log.
  - **§10 comment:** posted on #34 on 2026-12-02 (UTC) after Adit's OK on the final text. It ticks every box with its evidence. Jayden closed #34 the same day, so no issue is open. Adit's #57 (frontend PROGRESS and handoff) merged the same day.
- Nothing else queued on the backend side. The Windows encoding fix (PR #37) was approved by Adit at 83e49cb and squash-merged as 8377e7f on 2026-11-16: every file read and write in `backend/` and `demo/` names UTF-8. Adit reran it on Windows 11 with cp1252 as the default: the three tests that failed now pass (389 passed, 209 skipped for lack of Postgres there). To keep it that way, `PYTHONWARNDEFAULTENCODING=1 uv run pytest -q` turns any read without an encoding into an error.
- Optional, raised by Adit and not done: a `.env` saved by Windows Notepad or PowerShell 5.1 can start with a UTF-8 byte-order mark, which `utf-8` keeps as part of the first key; `utf-8-sig` in `demo/settings.py` and `env_file_encoding` would tolerate it. Nobody has hit it.

## Not verified
- The Fable provider has never called the real API: it is tested with a fake client only. Needs `ANTHROPIC_API_KEY` and `LLM_PROVIDER=fable` in `.env`.
- One sample investigation (`frontend/mocks/sample-data/`, from Adit's PR #35, merged to `main` as 36e3390) has provider `fable` to exercise that UI state; it is example data, not a real model run.
- The frontend reached `main` with PR #38 (squash b36be58). Against this backend it has been run only along the demo path (`docs/DEMO_SCRIPT.md`, 2026-11-17, Chromium in the Claude desktop app's browser pane, dev server): Overview, Agents, Anomalies, the trace page with its Investigation tab, the Replay dialog in both modes and the replay comparison. No console errors and no unexpected API errors. On 2026-11-18 a production build of `main` (fe86776) was checked against a scratch backend on port 8001: the five list pages, some filters across a reload, Acknowledge, Resolve and Reopen (API side), Overview, agent detail and the other trace tabs. On 2026-11-21 demo steps 1–7 ran in order on a production build of 4ac9ad6. On 2026-11-23 every F12 (#28) item Adit listed was checked live on a production build of `main` (3a170d2) against a scratch backend, and one authorized live replay ran through the real API and worker. Its `submit_invoice` ran for real against the demo's fake invoice service. The rest of #28's criteria (empty database, 422 and backend-down error states, a running execution and a queued investigation updating live) followed the same day after Adit's review of #48. What was and was not covered is in the script's log, after the 2026-11-18 list. Adit closed F12 (#28) on 2026-11-23.

## How to run
- `docker compose up -d`, then `cd backend && uv run alembic upgrade head && uv run uvicorn app.main:app`
- Live API docs: http://localhost:8000/docs. Reference with real examples: `docs/API.md`
- Seed: `cd demo && uv run python seed.py` (baselines plus the support-triage incidents; `--all` adds the schema-change and ghost-invoice failures; `--append` if data already exists)
- One demo step: `cd demo && uv run python run_scenario.py list`
- Replay: `cd demo && uv run python replay.py worker --fixed` in one terminal (without `--fixed` the agents run as shipped), then `uv run python replay.py request <execution_id>` in another, or the dashboard's Replay button
- Tests: `cd backend && uv run ruff check . && uv run pytest -q`; `cd sdk/python && uv run pytest -q`
- Smoke test over real HTTP against a running server: `cd backend && uv run python -m scripts.smoke`
- Shared-run demo: `cd backend && uv run python -m scripts.share_stack` in one terminal starts everything: dashboard on 3000, share page on 3001, API on 8001, share gateway on 8002. It builds the frontend each time, which replaces `frontend/.next`. `--tunnel` also opens the share page to the internet, `--backend-only` leaves the frontend out. Then `cd demo && uv run python share_demo.py` in another (`--model qwen3.5:4b` for the local model, with `ollama serve` running)
- Regenerate docs/API.md from a seeded server with a replay worker running against it (`cd demo && uv run python replay.py worker --fixed`): `cd backend && uv run python -m scripts.api_docs`
- On Jayden's machine `docker` is at `~/.docker/bin` and is not on PATH in non-login shells.
- The local dev database holds smoke-test and demo runs left over from verification. Reset it with `docker compose down -v` (Jayden's call) before seeding for the demo.

## What the frontend should know → Adit
- **Ids in paths**: an unknown or malformed id is always `404 not_found`, never 422.
- **Validation errors**: `details` is `[{loc, msg}]`; `loc` is an array such as `["body", "slug"]`.
- **Agents**: `success_rate` is all-time; `health` uses the last 20 terminal executions and open anomalies, so a high success rate can sit next to `failing`. `avg_duration_ms` is a rounded integer.
- **Executions list**: `started_after` inclusive, `started_before` exclusive. Unknown duration, tokens and cost sort last in both directions.
- **Timed-out executions**: `error` is `{type: "TimeoutError", message: "Execution timed out after <n> ms.", stacktrace: null}`.
- **Truncation**: `input`, `output`, `metadata` over 64 KB become the contract marker. Error messages, stack traces and log messages stay strings, cut to 64 KB with a `[truncated: N bytes in total]` note.
- **Trace**: `depth` 0 for a step whose parent is unknown; `offset_ms` never negative. A completed run with zero steps returns `steps: []` and a critical `ghost_completion` anomaly.
- **Stats**: a window is whole UTC buckets ending with the current one (24 hours, 7 days, 30 days). Overview totals equal the sum of the default timeseries. Running executions are in the overview, not in the points. `open_anomalies` and `total_agents` are not windowed.
- **Anomalies**: agent-level ones carry an `execution_id` (contract v1.1). `PATCH /anomalies/{id}` takes `{status}` only; any status may follow any other (a resolved anomaly can be reopened), and only `open` ones count towards `open_anomalies` and agent `health`.
- **Replay** (contract v1.2): `POST /executions/{id}/replay` returns `pending`; nothing runs until a replay worker is up, so a replay can stay `pending` indefinitely. Poll `GET /replays/{id}` until `completed`; `comparison` is null before that. A replay whose agent fails is still `completed` (the outcome says how it went). `live` without `authorize_side_effects: true` is `422 side_effect_authorization_required`, and the flag must be the JSON value `true`. Replaying a running execution is `409`.
- **Replay sources**: every step of a replay execution has `metadata.replay_source` (`recorded`, `executed` or `blocked`), mirrored in `StepDiff.replay_source` (null for a `removed` step). A blocked step fails with error type `SandboxRecordingMissing`. The Replay dialog's old line ("nothing external runs") is wrong; the corrected copy is in the message of commit 4b7568d.
- **Replay demo result**: replaying the schema-change failure gives `same_failure` with the agent as shipped and `fixed` with the parser fix (web_search `recorded`, summarize `added` and `executed`).
- **Investigations**: start automatically on failed or timed_out executions and on anomalies of high or above. `confirmed` only comes from a signature; with `rule_based` and no matching signature the root cause is `insufficient_evidence`. `provider` is `fable` only when the model's answer was used; otherwise `rule_based`, with the reason in `evidence_gaps`. `summary` is a deterministic template. POST returns the in-flight investigation (202) if one is queued or running.
- **`/health`**: `llm_configured` is true when the configured provider can run; `llm_model` is null for `rule_based`.
- **Cost**: `cost_usd` is set when an execution ends, from each step's own `model` and tokens at Anthropic's published list prices (`backend/app/services/pricing.py`). It is null when no step reported tokens, and also when any step that reported tokens has an unpriced or missing model or reported only input or only output; a partial sum is never shown. It covers reported input and output tokens only: no prompt-cache, batch or fast-mode pricing. Executions that ended before B14 keep null.
- **Demo data**: the fake LLM is `demo-llm-1`, which has no price, so `cost_usd` is null on every demo run. Label it as unknown, not as $0.
- **Sharing (contract v1.3; for the `/live` page and the forwarder)**:
  - The "Scripted" or "local model" label (A12) needs no new field: the run's `config.params.mode` is `scripted` or `local_model`, and `config.model` is the model's name. If the script took over during the run, the trace has a step named `switch_to_script`.
  - The forwarder sends `/api/v1/share/*` to `http://127.0.0.1:8002`, passes `Cookie`, `Authorization` and `Set-Cookie` through, does not buffer the stream, and closes its request to the gateway when the browser leaves.
  - It must set `X-Forwarded-Proto` itself (`https` behind a tunnel). The cookie is `Secure` only then.
  - There is one cookie per browser. Joining a second link replaces the first seat, so trying controller and viewer on one laptop takes two browser profiles.
  - `EventSource` cannot read a 401. If the stream does not open, ask `GET /share/session`.
  - Call `close()` on `end` and on `revoked`. Otherwise `EventSource` reconnects every 3 s: after `end` it gets `hello` and `end` again, after `revoked` a 401.
  - A client that rejoins with its cookie keeps the name it first joined with.

## Decisions (backend-internal)
- No paid API calls: `LLM_PROVIDER=rule_based` everywhere (config default, `.env.example`, the demo, tests, docs examples). Fable is an optional provider that needs `ANTHROPIC_API_KEY`; nothing may claim the demo used it.
- Session handoffs are committed, one file per side (#41): this side writes only `.claude/state/handoff-backend.md`, so the two sessions never conflict. The hook-written `snapshot.md` stays git-ignored. Durable status still lives in the PROGRESS files.
- 405 responses use the envelope with code `bad_request` (the contract lists no code for 405).
- `POST /agents` keeps stored values for fields left out of an update; explicit `null` clears.
- Ingestion: duplicates are dropped before every other rule; a step id can be started once; a terminal event leaves running steps running; payloads are stored with defaults filled in; durations come from client timestamps, clamped at 0. The execution row is locked for the batch.
- The sweeper times an execution out by appending an `execution.timed_out` event through the ingest path, re-checking staleness under the row lock. It also runs any investigation still queued.
- Baseline: last 20 completed, non-replay executions that started no later than the one evaluated. p95 is nearest-rank. Agent-level rules fire only on an execution that is itself part of the pattern.
- `tool_http_error` only considers the last tool call up to the failing step, so a 429 the agent recovered from is not blamed for a later failure.
- Fable requests use structured outputs (`output_config.format`), effort `medium`, and the server-side refusal fallback; `model` records the model that answered. Forced tool use is not used: the model rejects it.
- SDK: zero runtime dependencies; the execution is created lazily by the background thread, so the agent never waits on Ghostwatch. `@gw.llm_call` reads token usage from a returned `usage` dict.
- Demo seed backdates over 6 days so all of it is inside the 7-day window. Scenarios change only a fake service.
- Replay: the server never runs agent code. A worker (`gw.ReplayWorker`) polls for pending replays of agents it has registered, claims one (a conditional UPDATE, so exactly one worker wins) and runs the agent's own function with the original input. The comparison is computed when the replay's execution ends.
- Sandbox: recordings are matched per tool or step name in call order. A recorded failure is raised again as the same exception class when the agent's module or the builtins have it. A recording that was truncated (over 64 KB) is blocked rather than served, and a truncated original input fails the replay with `ReplayNotPossible`. A served LLM recording reports no tokens for the replay.
- Pricing: exact model ids only (no prefix or fuzzy matching), so a Bedrock or Vertex id is unpriced. Claude Haiku 5.5 uses its higher price when a step's input is over 100,000 tokens. Retired and retiring models are not in the table. Prices were read from the published page on 2026-11-15; update the table and the date together.
- `@gw.tool` without `side_effects` means `side_effects=True`. The demo's read-only tools (`web_search`, `retrieve_kb`) declare `side_effects=False`.
- The sandbox only governs `@gw.tool` and `@gw.llm_call`. Code an agent runs outside those decorators runs in every mode.
- The schemas enforce contract invariants (citations resolve, `signature` exactly when `confirmed`, `report` exactly when `completed`, a live replay is authorized, ≥ 1 evidence item, title ≤ 80 chars), so fixtures that break them fail B15.
- OpenAPI: FastAPI's default validation-error schema is removed; every documented error is the envelope.
- Tooling: tests use `httpx2`; pytest treats warnings as errors; long literal lines are allowed in tests.

## Contract change requests (history: there is no contract since 2026-12-28)
- **v1.3, multiplayer M1**: approved by both and merged into `multiplayer` on 2026-12-25 (#63, 13974c3), with Adit's three fixes: §14 on refreshing `sdk_last_poll_at`, the fixtures README on who authors the files, and squash-merging with both as co-authors. Tested before Adit's commit: 781 backend tests, and in a copy of the frontend with stand-ins for Adit's part, `validate-fixtures`, typecheck, lint, 195 unit and 42 e2e tests. What version 4 added:
  - §13/§14 `StreamHint.control_revision` (Q1, instead of `last_delivered_ordinal`): goes up when anything in `RunControl` or an intervention changes, except `sdk_last_poll_at`. It never goes down. A controller link that expires shows with the stream's next frame, at most 15 s later.
  - §13 `ping` (Q4): a real event with a `StreamHint`.
  - §14 `RunControl.held_before`: set exactly while `paused_since` is.
  - §14 after a run ends: `state` keeps its last value; clients decide by the execution's status.
  - §13 forwarder: `X-Forwarded-Proto` comes from the scheme of `SHARE_PUBLIC_ORIGIN`.
  - Settled without code: a shared trace may mention the agent's other runs in M1, as a known limit (Q2); a call refused with `SideEffectBlocked` counts as a failed call (Q3).
  - Fixtures: the draft now has all of them as files, 33 new and 11 changed (the 33rd, a `RunControl` in `resume_requested`, was Adit's wish), with a second controllable run (`exe_…6b`) that goes through every control state. A script made them by playing two stories against this backend. The stream frames are put together from its hints, and the list, agent and stats files are calculated from today's fixtures.
  - One-off exception, agreed by both: the contract PR also carried Adit's types and our `test_openapi.py` and `docs/API.md`, because CI could not be green otherwise. CONTRIBUTING.md otherwise allows only `contract/` there.
- Rules that building the first version added on 2026-12-23, all in the draft:
  - §5 rule 7: an event must also refer to the right kind of intervention (`control.paused` to a pause, and so on), otherwise 422.
  - §5 rule 8: a `control.paused` or `control.pause_expired` that arrives while a resume is waiting leaves the state at `resume_requested`.
  - §8 `stale_execution.v2`: polls count while the agent is really held (after `control.paused`, until the event that ends the hold), whatever has been requested since. For such a run the evidence also has `last_poll_at`.
  - §8 `duration_spike.v2`: when a run was paused, `observed` is `{duration_ms, paused_ms}` instead of a number.
  - §14 `paused_ms`: a hold that is still open when the run ends counts up to the terminal event. `paused_since` is null once a run has ended.
  - §14 `/commands`: a run that has ended still answers, so the SDK does not take it for an outage.
  - §13 links: making a new controller link sets `revoked_at` of an expired one to its `expires_at`.
  - §13 cookie: one per browser, so a second link replaces the first seat. `Secure` depends on `X-Forwarded-Proto` from the forwarder.
  - §13 bodies: more than 64 KB is `400 bad_request`; credentials are checked before the body is read.

## Known issues / tech debt
- A run that ends more than 24.8 days after it started cannot be stored: `duration_ms` is a 32-bit integer in the database, so the terminal event fails with "integer out of range". The sweeper hits this for a run left `running` while the backend was off that long: it logs the error on every pass and the run stays `running`. Found on 2026-12-24, in v1 as well, not fixed. The fix is a migration to BIGINT for both `duration_ms` columns.
- Contract fixtures show token totals for the running run `exe_…4a`. The backend fills them in when a run ends (contract §5 rule 5), so a live answer has null until then.
- Multiplayer: a pause can hold the agent right at a tool it has already decided to call. If someone sends an instruction and then resumes, that call runs before the agent reads the instruction. An agent narrows this by opening a step and calling `run.instructions()` right before it decides; the gap between that check and the tool remains.
- Multiplayer: a controllable run gives up on recording at 10,000 waiting events; events still waiting are lost if the agent's process exits during an outage; a server without v1.3 refuses to record a controllable run (422); a pause holds the calling thread (the SDK has no async support).
- Multiplayer: a controller who opens a second link in the same browser loses the controller's seat; the owner has to revoke the link and make a new one.
- Multiplayer: Ctrl-C on the gateway while a stream is open takes about 3 s and logs a `CancelledError` traceback from uvicorn. The stream does end.
- Multiplayer: `scripts.share_stack` seeds only an empty `ghostwatch_demo`, so its history drops out of the 7-day window after a week. Drop that database to get fresh history (Jayden's call); it also holds test runs from 2026-12-23.
- Multiplayer: the live-stream and demo tests (`test_live.py`, `test_share_demo_e2e.py`) depend on timing. On 2026-12-25 three of them failed with timeouts and a deadlock while the Mac was overloaded (load about 80); all 781 backend tests passed on the same code in a run of their own right after.
- The contract has no way for a worker to report that it could not start a replay. The worker instead opens the replay's execution and fails it with `ReplayNotPossible`, so the reason is visible. A replay that no worker ever claims stays `pending`.
- `GHOSTWATCH_API_KEY` in `.env` is still the placeholder from `.env.example`.
