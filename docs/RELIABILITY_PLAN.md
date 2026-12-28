# Reliability: the build plan

**Status: agreed by Jayden and Adit on 2026-12-28, and being built.** What is done stands in the progress files. There is no
API contract any more (#81, 65c86f5), and Adit's plan for agents that don't use our SDK runs next to this one (D10).

The goal is one sentence: **Ghostwatch proves what an agent really did, and turns each failure into a tested rule.**

- **What this file holds:** decisions, design, tasks and order. The backend's code decides what the API looks like, in the
  PR that builds each part (section 8). The names used here are proposals until then.
- **Where things stand** goes into `backend/PROGRESS.md` and `frontend/PROGRESS.md`, not here.
- **Evidence:** the gaps come from test runs on `main` at ce46eeb on 2026-12-25, with test agents we wrote ourselves.
  They show what the rules do. They are not real-world rates. Row 10 describes `multiplayer` since #84. RJ1's bench
  repeats these measurements.

## 1. What is wrong today

| # | Agent behaviour | Today | Fixed by |
|---|---|---|---|
| 1 | Repeats the same step forever | Not flagged while it runs. A new agent is never flagged | RJ4 |
| 2 | Keeps calling a tool that fails | Flagged only after the run ends | RJ4 |
| 3 | Loops with a different input each time | Only after the run ends, and only with 5 earlier runs | RJ5 |
| 4 | Hangs before its first step | The run never appears in Ghostwatch | RJ6 |
| 5 | Behaves badly several times | The spike rules take it for normal: from the 2nd bad run after 6 normal ones, from the 3rd after 20 | RJ7 |
| 6 | Uses a new tool that changes something | `low`, and unflagged the second time | RJ7 |
| 7 | Skips a step nobody declared | Missed | RJ8 |
| 8 | Reports a success that never happened outside | Missed: we only see what the agent reports | M2 |
| 9 | Uses the right tool with a harmful value | Missed | M3 |
| 10 | **Is slow but healthy** | The run ends as `timed_out`. What the agent reports afterwards is stored, and the run is investigated again | Built (RJ2c) |
| 11 | **Fails once and recovers, in every run** | `repeated_tool_failure` high from the third run | RJ3 |

Rows 10 and 11 make a healthy agent look broken. Row 10 was worse until #84:
- **The investigation said something untrue.** It called it "confirmed" that the slow step "never finished". Since RJ2c it says that
  the step "had not reported its end" when the execution timed out.
- **A late report could be lost without a warning.** The sweeper's `execution.timed_out` event takes the next free `seq`, and
  the agent's SDK uses the same `seq` for its next event. The backend counted that event as a duplicate and answered `202`.
  #84 made it a `409 execution_already_terminal`, and the SDK logged a warning.

The late report itself was still lost after that. RJ2c keeps it.

## 2. Decisions

| # | Question | Decision | Why |
|---|---|---|---|
| D1 | When, and on which branch? | On `multiplayer`, starting now, next to J11 and J12. RJ2c and RJ9 wait until J12 is merged | The first plan was to wait for all of M2. On 2026-12-28 Jayden decided to start at once. J12 changes investigations, and so do RJ2c and RJ9: one after the other avoids two open changes to the same code |
| D2 | In which order? | M1 correct detection, M2 outcome checks, M3 tool limits | M1 repairs trust in what we already show. M2 is what sets us apart |
| D3 | May Ghostwatch stop an agent? | Only at a limit its developer declared. Everything else only raises a flag | A wrong guess must never stop a healthy agent |
| D4 | What happens to an agent that reports again after a timeout? | The run stays `timed_out`. Its late events are kept and shown, and the investigation runs again | Statistics, replays and shared pages treat the end of a run as final |
| D5 | Is there a ceiling for a new agent that declares none? | Yes: `medium` at 500 steps | Without it, row 3 stays open for new agents. **500 is a starting guess.** Set it from measured runs (RJ1) before release |
| D6 | How does somebody say "this is normal now"? | A new anomaly status, `expected` | Without it, RJ7 would flag a deliberate change for ever |
| D7 | Where do limits live? | In the agent's code, not in the dashboard | Dashboard endpoints have no login, so anybody who can reach them could change a limit |
| D8 | Is a blocked call a tool failure? | No. This reverses a rule that both approved with multiplayer: a refused call is a failed step and counts like any other failure | A block is the pause or the limit doing its job. The price: an agent that keeps trying a tool blocked by a pause isn't flagged until a ceiling catches it (RJ5) |
| D9 | Does a limit also hold outside `gw.execution`? | Yes, for tools that declare one | A safety limit that is silently off is worse than none. Tools without limits keep today's behaviour |
| D10 | How does this share the time after M2 with the plan for agents that don't use our SDK? | Side by side, one person on each. Both measure first. RJ2c and RJ3 are done before Claude Code sessions are connected (section 7) | Both agreed on 2026-12-28 that the other plan starts after multiplayer's M2. The two share little code, and that plan brings in agents that could set off today's false alarms |

**What else was agreed (2026-12-28):**
- **Who builds what:** Jayden's side builds this plan, and Adit's side the one for agents that don't use our SDK.
- **Adit's condition:** the framework comes first and works for any agent or task. Adapting it to one company comes later. So
  M1 to M3 are built as general tools and tested on our own demo agents.
- **D8 reverses a rule of multiplayer.** The trace still shows a blocked call as a failed step. Nothing changes before RJ4.
- **RJ17 goes to Adit's side,** as part of the hooks adapter. Both sides agree on its design before RJ10 and RJ13 are built.

## 3. Rules every part follows

- **General tools.** No part is made for one industry, company or task. The refunds in this file are only the example of our
  demo agent.
- **Facts and guesses stay apart.** Rules, checks and suggestions are plain code. An LLM never decides that something is
  confirmed, never sets a limit and never writes a check result.
- **"Don't know" is a result.** A check that could not run says so. It never counts as a pass.
- **Recording stays fail-open, limits don't.** If Ghostwatch is down, the agent goes on. A declared limit is checked inside
  the SDK, so it holds without the backend.
- **An early flag must be impossible to take back.** A rule may run on a running execution only if later events cannot make
  it untrue.
- **Little cost per step.** Limits are checked inside the agent's process, and sending stays on the background thread.
  Nothing in this plan makes a step wait for the network. Outcome checks run once, at the end of the run.
- **No special cases** for a demo scenario or a test.

## 4. M1: correct detection

**RJ1. A bench to measure with (built).** One script, `demo/detection_bench.py`, runs the test agents from both test rounds through
the real SDK and a real backend: loops, failures, hangs, rogue actions and normal agents. It prints what was caught, what was
missed and which normal agents were flagged. It also runs `refund-desk-local-model`, our only agent with a real model.
Later milestones add their own cases. We publish only numbers that this script printed.

**RJ2. Honest timeouts,** in three parts. The first two are merged (#84).
- **RJ2a, the wording: done.** The verdict was "… had not finished when the execution timed out" (reworded in RJ2c). The advice covers a slow step
  as well as a stuck one.
- **RJ2b, an honest `409`: done.** Any other event on the `seq` that the timeout took gets `409`, a log line too, with the event in
  `details.rejected_seq`. Real resends still count as duplicates. After this `409` the SDK drops what was refused, logs one
  warning and goes on sending log lines only.
- **RJ2c, keeping late events (built).** They are stored instead of refused, but only when the sweeper ended the run and not
  the agent. Late step events complete their steps. The investigation runs again, with the late report as a fact. For runs that
  the sweeper ended, this replaces the `409`, so the SDK has no reason to stop sending steps.
  - It also has to cover a case from Adit's review of #84: a controllable run that is timed out while the agent can't reach
    Ghostwatch. What the agent held back in that time is lost today, with a warning.
  - **The numbers:** the sweeper's event keeps the next free `seq`, and what the agent numbers from there on is stored one
    higher. So the log stays append-only, `last_seq` goes on rising and `after_seq` paging stays complete, without a migration.
    The sweeper marks its event with `{"ended_by": "ghostwatch"}`. Runs that were timed out before have no mark and keep the `409`.
  - The run stays as it ended, also its tokens and cost. Only `step_count` goes on, because it counts the steps in the trace.
  - It is investigated again once, when the agent reports its own end, not after every late batch: with a paid model that
    would cost money each time. An agent that never reports an end gets no second investigation.
  - Interventions stay `not_applied`, even if a late event confirms one. The event is in the log.
  - `timeout_in_step` now says that a step "had not reported its end". A step may have finished in time while the agent
    couldn't reach Ghostwatch, so "had not finished" could be false.
  - Left for RA4: the trace shows a late step like any other. Only the raw events and the investigation say that it came late.
  - The tests of #84 that expect the `409` after a sweeper timeout change with it.

**RJ3. Recovered failures (built).** The "last 3 executions" half of `repeated_tool_failure` counts a tool only if its last call in
that run failed. Three failures inside one run still count, recovered or not.

**RJ4. Loops while they run (built).** Adapts the local trial (`contract/live-loops` a945f40 and
`claude/rogue-agent-test-2d80e2` 6bc863c) to `multiplayer`. Since #81 it conflicts in `engine.py`, `rules.py`, `ingest.py`,
`sweeper.py`, `tools.py` and `docs/API.md`, and it still edits the deleted contract. Changes to the trial:
- What its contract text says about `repeated_step` moves to where the other rules are described: `thresholds.py` and
  `backend/scripts/api_docs.py`, which generates `docs/API.md`.
- **Blocked calls don't count as failures (D8).** `repeated_step`, `repeated_tool_failure` and `excessive_retries` skip steps with
  the error type `SideEffectBlocked`. That includes the "last call" that RJ3 looks at.
  - **In the SDK,** `_record_tool_result` leaves the failure count as it is after a block. It doesn't add one, and it doesn't
    reset it like a success does. Otherwise the next real call would show a wrong `attempt`, also in the trace's badge.
  - **In the backend,** the rules skip those steps themselves, because older SDKs still send high `attempt` values on them. With
    an older SDK, a real call after a block can still carry one.
  - `test_no_refund_is_paid_while_a_pause_is_unresolved` expects `repeated_tool_failure` and `excessive_retries` from four
    blocked refunds. It changes on purpose, in the same PR.
  - The pages already label these steps "Blocked by a pause", so they need no change.
- **A step counts once it has ended.** While it runs, nobody knows whether a pause will block it.
- Nothing is announced to shared pages: they don't show anomalies, and a stored anomaly moves none of the numbers that make
  them refetch. A page that shows anomalies there needs such a number first.

In the trial, 10 of 12 kinds of loop were flagged, 8 of them while they were running (with a sweep every second; the other 2
runs were flagged at their end). With the default 30 s sweep, three endless loops were flagged 8, 17 and 29 s after
their 10th repeat. 3 of 12 normal agents were flagged until their repeating tools declared `may_repeat=True`. The bench's numbers for the version
that was built are in `backend/PROGRESS.md`.

**RJ5. Ceilings while it runs (built).**
- `config.limits` takes `max_steps`, `max_tokens` and `max_duration_ms`. Going over one raises `run_limit_exceeded`, high.
  The default of D5 raises it as medium. It only applies to a run that declares no limit at all: with one anomaly per type,
  an early medium flag would hide that a declared limit was passed later.
- `token_spike`, `duration_spike` and `unexpected_pattern` also run on running executions, for agents with a baseline.
  Tokens, steps and tools only add up, so those flags stay true. Another run can end in the meantime and change the
  baseline. If the finding is weaker or gone by the end because of that, the flag keeps the numbers it was raised with.
- **Durations of controllable runs are only judged at the end**, for `duration_spike` and `max_duration_ms` alike. A pause or
  a wait for people is only known in full once it is over. Checked earlier, a paused run would be flagged for waiting.
  `max_duration_ms` counts the same time as `duration_spike.v3`: without pauses and without the wait before the first step.
- **`max_steps` counts blocked steps too.** While a run is going, it is what catches an agent that keeps trying a tool blocked
  by a pause, now that the rules of RJ4 skip those steps.
- Tokens are added up from the steps that have ended. A model call that is still going isn't counted yet, and an agent that
  reports no tokens has no token ceiling.
- Durations of a running run go up to the time stamp of its newest event, so both ends are the agent's clock, as in
  `duration_ms`. The first plan was to use the server's own times. But events can arrive long after they happened, for
  example after an outage, and a quick run would then be flagged as slow. The price: a run that hangs without sending
  anything isn't flagged by its duration before it times out.
- **Log lines still count as a sign of life.** Ignoring them was our first idea, but it would time out a healthy agent that
  logs its progress during one long step. An agent that hangs while something keeps logging is caught by its duration, unless
  the run is controllable: that case stays open.

**RJ6. Open the run at once (built).** `Transport.open` already created a run before its first event, for controllable runs.
Now every run uses it. A hang before the first step shows up as `running`, and the sweeper ends it.
- The other side of it: an agent that loads for longer than `timeout_ms` inside `gw.execution` is now timed out. Before, its
  run only began to exist with its first event.
- An outage while a run has no events yet doesn't count towards the five attempts after which the SDK gives a run up.

**RJ7. Bad runs don't become normal (built).**
- A run with an anomaly of medium or above stays out of the baseline until somebody marks that anomaly `expected`.
- **What `expected` does to the next runs.** Letting one run into a baseline of 20 moves neither the median nor the p95, so
  the next run would be flagged again. For `duration_spike` and `token_spike`, the threshold is therefore at least 1.5 times
  the accepted value, for as long as that run is among the 20. By then, runs like it fill the baseline. For a duration, the
  accepted value is the time that `duration_spike.v3` compares. A tool that was accepted stays accepted. For every other
  type, `expected` closes the anomaly and saves the next investigation of the same problem, but the next run is flagged
  again: a polling tool needs `may_repeat`.
- A tool that is not in the baseline is `high` if it has side effects, and stays flagged until it is marked `expected`. A tool
  that doesn't declare `side_effects` counts as having them, as everywhere else. A read-only tool stays `low`. So does a tool
  that an earlier normal run used, but none of the last 20: some tools are rarely needed, and the first plan would have
  raised an alarm each time.
- A flag below `high` can rise while the run goes on. Otherwise a harmless new tool would hide a dangerous one until the end.
  When it rises, it is `open` again. For the same reason, an anomaly can only be marked `expected` once its run has ended.
- An agent with a lasting change would now be flagged in every run, and every high flag queues an investigation. With a paid
  model that costs money. So a run doesn't queue one if the agent's last investigated run had the same problems: the same
  types, about the same tools, steps or limits. Another tool that fails, another new tool with side effects, another step
  that loops or is missing is a new problem and is investigated. Failed and timed-out runs are still always investigated.
  An `acknowledged` or `expected` anomaly counts like an open one here: somebody knows about it already. A `resolved` one
  doesn't: it is back.
- **The price.** An agent that is flagged in every run never gets a baseline, so its spikes and new tools aren't noticed until
  its polling tools say `may_repeat`. And a low flag keeps no run out: a usual step that is missing is flagged once.

**RJ8. A usual step is missing (built).** `unexpected_pattern` also fires, as `low`, when a completed run lacks a step that completed
in every baseline run, with at least 10 such runs. It stays low because agents have legitimate branches. The text suggests
declaring the step in `expected_steps`, which turns a miss into `ghost_completion`. A run that somebody paused or instructed
isn't checked: they may have told the agent to leave the step out.

**RJ9. Investigations name the loop (built).** A new signature, `stuck_in_loop`, applies when a run failed or timed out while it was
still repeating. It confirms that the run was repeating this step. It doesn't claim to know why. It builds on RJ4.
- "Still repeating" means: 10 or more since the last new tool call, and the next round was not overdue. An agent that got out of
  its loop and failed later is not matched.
- It comes after the three signatures that name an error, because an error explains more, and before `timeout_in_step`.

## 5. M2: outcome checks

A developer adds a small function that looks up what really happened. It returns what the system shows, or `None` for
"nothing there", and Ghostwatch compares that with what the tool reported:

```python
def refund_is_booked(call):
    total = payments.total_refunded(call.input["order_id"])
    return gw.seen(total or None, expected=call.input["amount"])


@gw.tool(side_effects=True, verify=refund_is_booked)
def issue_refund(order_id, amount): ...
```

| The tool reported | The system shows | Result |
|---|---|---|
| Success | The expected value | `confirmed` |
| Success | Something else, or nothing | `mismatch`: reported, but not there or not right |
| Failure | Nothing | `confirmed`: the failure is real |
| Failure | Something | `mismatch`: it went through anyway, and a retry would do it twice |
| Either | The check failed, took too long or never ran | `unknown`, shown as "couldn't check" |

A `mismatch` raises `outcome_mismatch`, critical, whatever the run's status. A tool that declares no check is shown as "not
checked", so nobody takes it for a pass.

- **When:** at the end of the run, before its terminal event, with 10 s for all checks together. The agent isn't slowed down in
  between, and slow systems get a moment to catch up. The terminal event keeps the time at which the agent finished, so
  checks don't lengthen the run.
- **Retries:** checks run at the end, so a failed call that was repeated with the same input is covered by the last such call.
  Otherwise every recovered retry would look like a failure that went through.
- **What the check must look up:** everything that was booked under a key that belongs to this call, not just the first
  record. Then a double payment shows as twice the expected value. `docs/API.md` has to explain this with an example.
- **Recorded as** an `outcome.checked` event with the expected and the observed value. The trace shows it on its step.
- **Investigations** get the signature `outcome_mismatch`. Its text says what the check saw: "The check refund_is_booked
  found no refund for ORD-3103." It doesn't say more than that.
- **Replays:** a call served from a recording or blocked has no outcome, so its check doesn't run.
- **Credentials** stay in the agent's process. Ghostwatch only gets the two values. They can be personal data, so
  `docs/API.md` has to say that they are stored.
- **What it proves:** the check doesn't depend on the model or on what the tool returned, if it asks the real system by its own
  key. It does depend on the developer's code and runs in the agent's process. It is evidence, not a tamper-proof receipt.

## 6. M3: tool limits, tested on past runs

**Limits (RJ13).** Declared on the tool, checked before it runs:

```python
@gw.tool(side_effects=True, limits=[gw.max_value("amount", 200), gw.max_calls(20)])
```

- Also `gw.Agent(allowed_tools=[...])`, for agents that share a module of tools.
- A new limit starts as `observe`: the call runs, and the step records that it would have been blocked. `enforce` is a second,
  deliberate change.
- Over the limit, the tool isn't called and the step fails with `ToolLimitExceeded`. A value that can't be checked, such as a
  missing argument or text instead of a number, is blocked as well.
- A blocked or would-be-blocked call raises `tool_limit`, high.
- A blocked call isn't a tool failure or an attempt (D8), so the SDK and the rules treat `ToolLimitExceeded` like
  `SideEffectBlocked`. In `observe` the call runs, and its own result counts as usual.
- **Known limit:** only calls through `@gw.tool` are covered. This protects against mistakes. It is not a sandbox for hostile code.

**Backtest (RJ15).** "What would `amount ≤ 200` have done to this agent's stored runs?" The answer has the number of calls
checked, how many would have been blocked, in which runs, and how many could not be checked, because inputs above 64 KB are
stored truncated. Runs are split into good ones (completed, no open anomaly of medium or above, no mismatch) and the others.
It only reads. It shows what a limit would have done to past calls, not how the agent would have reacted.

**Suggested limit (RJ15).** On a flagged run, Ghostwatch looks for a number in a tool call that lies outside everything seen in
the agent's good runs. If it finds one, it suggests the highest good value as the limit, with its backtest and a line of code
to copy. If it finds none, it says that no limit would have separated this run from the good ones.

**Replay (RJ16).** Limits also apply in a sandbox replay, to recorded calls too. So the developer can add the line, replay the bad
run and see the call blocked, without touching a real system.

## 7. Tasks

"RJ" tasks are backend, SDK and demo, "RA" tasks are frontend. By habit Jayden's side takes the first and Adit's the second,
but since #79 either side may take any of them.

- **Sizes** are first guesses in S, M or L, not days. The real sizing comes after RJ1: Jayden's side sizes the RJ tasks, and
  Adit the RA tasks.
- **RA1, RA2, RA5 and RA8 are gone.** They were contract reviews, types, labels and example files. There is no contract to
  review, and the rest belongs to the RJ task that needs it (section 8). The RJ sizes don't include that yet.

### M1: correct detection

| # | Backend, SDK, demo | Size | # | Frontend | Size |
|---|---|---|---|---|---|
| RJ1 | Detection bench | M | RA3 | "This is normal now" on an anomaly, with what it changes. RJ7 brought a plain button, "Mark as expected"; explaining what it changes is still open (notes below) | S |
| RJ2c | Honest timeouts: keep late events. RJ2a and RJ2b are done (#84) | M | RA4 | Trace page: anomalies on a running run, and what arrived after a timeout (needs RJ2c and RJ4) | M |
| RJ3 | Recovered failures don't count in the streak | S | | | |
| RJ4 | Adapt the live-loop trial | M | | | |
| RJ5 | Ceilings and spikes while running | M | | | |
| RJ6 | Open every run at once | S | | | |
| RJ7 | Baseline without bad runs, `expected`, new tools, fewer repeat investigations | M | | | |
| RJ8 | Missing usual step | S | | | |
| RJ9 | `stuck_in_loop` signature | S | | | |

**Notes for RA3,** the first three from the review of #90:
- "Mark as expected" is offered on a running run and only refused after the click. The card could leave it out until the run
  has ended.
- Its explanation is only a `title` tooltip, which touch screens and keyboard users never see.
- "counts for its baseline again": "again" doesn't fit a run that was never in the baseline.
- The Investigation tab of a run without a report says that investigations start automatically for every high or critical
  anomaly. Since RJ7, a problem that the agent's last investigated run had too doesn't start one.

**Done when,** in the bench:
- no report says "confirmed" about something untrue, including the slow agent of row 10
- every loop kind that the trial flagged is flagged while it runs, if it goes on for at least two sweeps after its 10th repeat
- the two kinds that it missed are flagged when they pass a declared ceiling, a baseline or the default of D5. The bench runs
  them longer for that: they had 17 and 35 steps in the trial. A short one of a new agent without a ceiling stays unflagged
- no normal agent gets a high or critical flag once its tools are declared; undeclared ones are listed separately
- the second and the third bad run in a row are flagged like the first
- what a slow agent reports after a timeout is in the trace, also if it couldn't reach Ghostwatch in the meantime

### M2: outcome checks

| # | Backend, SDK, demo | Size | # | Frontend | Size |
|---|---|---|---|---|---|
| RJ10 | SDK: `verify=`, `gw.seen`, time limit, retries, replay rule | M | RA6 | Outcome on each tool step: confirmed, mismatch, couldn't check, not checked (needs RJ11) | M |
| RJ11 | Ingest `outcome.checked`, rule and signature `outcome_mismatch` | M | RA7 | Expected and observed side by side in the investigation (needs RJ11) | S |
| RJ12 | Demo: the fake shop and invoice services can be asked what they booked, and can lose a booking | S | | | |

RJ11 is merged before RJ10, or in the same PR: today's backend refuses a whole batch if it holds an event type that it
doesn't know.

**Done when** the bench shows that
- a refund that reports success but was never booked is critical, with both values
- a refund that failed but went through is critical, and one that really failed raises nothing here
- a failed refund that succeeded on the second try raises nothing here, and one that was paid twice is critical
- a check that fails shows "couldn't check".

### M3: tool limits

| # | Backend, SDK, demo | Size | # | Frontend | Size |
|---|---|---|---|---|---|
| RJ13 | SDK: limits, `observe` and `enforce`, `allowed_tools` | M | RA9 | Backtest form and result on the agent page (needs RJ15) | M |
| RJ14 | Rule `tool_limit` | S | RA10 | Suggested limit on a flagged run, with the line to copy (needs RJ15) | S |
| RJ15 | Backtest endpoint and suggested limit | L | RA11 | Blocked and would-be-blocked calls in the trace, with their own label: the page only knows `SideEffectBlocked` as a block today (needs RJ13) | S |
| RJ16 | Limits in sandbox replay | S | | | |

**Done when** a refund of 50,000 is stopped before the tool runs, also with the backend switched off; the suggested limit comes with
its backtest; and a sandbox replay of the bad run shows the call blocked.

### Order

- **Change nothing in the API's shape:** RJ1, RJ3, RJ6, RJ8 and RJ9. RJ3 still changes what happens today (section 8).
- **Each task is its own PR** into `multiplayer`, with its API change in it. Once an RJ PR is merged, its RA task can start.
  Until the RA task is done, the UI says "Not implemented" where something is missing.
- **Before starting a task,** look at the open PRs and at the other area's `PROGRESS.md`, so that two people don't change the
  same files.
- **If time runs short:** keep RJ1 to RJ4 and all of M2, and leave M3 for later. Don't cut RJ2c.

### Next to the plan for agents that don't use our SDK

That plan is Adit's. Both agreed to it on 2026-12-28, and `backend/PROGRESS.md` sums it up under "Next up".
Its steps: (1) measure what the SDK costs per step, (2) faster pausing, (3) Claude Code hooks, (4) a model gateway,
(5) framework adapters, (6) OpenTelemetry intake.

The order for both together (D10):
1. Its step 1, and RJ1 here. Both only measure, so they can be built at the same time.
2. Sizing: the RJ and RA tasks get real sizes, with what RJ1 has shown.
3. RJ2c and RJ3 here, step 2 there.
4. Step 3 there, and the rest of M1 here.
5. The later steps there, M2 and M3 here. Adit's side builds RJ17 in the hooks adapter from step 3. Both sides agree on its
   design before RJ10 and RJ13 are built, so that both ways use the same words for limits and results.

- **Why RJ2c comes before the hooks:** by default a run is timed out after 5 minutes without an event, and what it reports
  afterwards is refused, except log lines. A Claude Code session that waits for a person could run into that. It depends on
  how the hooks adapter, which isn't designed yet, maps a session to runs. A longer `config.timeout_ms` only moves the limit.
- **Detection can cover every agent,** because the rules run in the backend on the recorded steps. That assumes each way in
  records the same fields as our SDK, such as the tool's name, its input and the attempt.
- **Outcome checks and tool limits don't yet.** They are declared on `@gw.tool`, so an agent without our SDK shows "not
  checked". RJ17 is the first step to change that.
- **Cost per step:** RJ4, RJ6, RJ10 and RJ13 change the SDK, so they have to stay within the margin that step 1 sets.
- **Not at the same time:** step 2 and RJ6 both change how the SDK sends events. The sweeper also counts the polls of a paused
  run, and step 2 makes those rarer.
- **Open question for RJ1:** three failed calls of one tool in a run are flagged as `high`. A coding agent uses one tool, its
  shell, for very different things, so that may be normal there. The bench needs recorded sessions of that kind.

**RJ17. Checks and limits through Claude Code hooks (Adit's side; not designed or sized).** A `PreToolUse` hook runs before
each tool call and can refuse it. That is the place where a limit has to act. What this says about hooks is from
code.claude.com/docs/en/hooks, read on 2026-12-28. To settle first:
- **Where they are declared.** D7 says in the agent's code, but a Claude Code session has none of ours. A file next to the hook's
  own settings would be the closest thing.
- **What can be limited.** A limit such as `max_value("amount", 200)` needs an input with named fields. A shell command is one
  long text, so a limit on its values can't work the same way.
- **What happens when the hook fails.** If it times out or can't reach the local listener, the call goes through by default.
  A limit must not fail open (section 3), so its hook needs `onFailure: "block"`. Recording has to stay fail-open, so the two
  can't share one hook setting: otherwise a stopped listener would block every tool.
- **Who runs an outcome check, and when.** With our SDK it runs in the agent's process at the end of the run. The hook at the end
  of a session gets only 1.5 seconds by default, so the local listener would probably have to do it.
- **The other ways in:** OpenTelemetry intake only watches, so it can't enforce a limit. The model gateway sits before model
  calls, not before tool calls, so it's unclear whether it could. The framework adapters have to be looked at one by one.

## 8. API changes

There is no contract to write or agree on (#81). Each task follows "Changing the API" in `CONTRIBUTING.md`, in one PR: the
backend with its tests, `frontend/lib/api/types.ts`, and the sample data in `frontend/mocks/sample-data/`.

| Task | What changes in the API or in a rule | Existing behaviour changes |
|---|---|---|
| RJ2c | Late events after a sweeper timeout are stored instead of refused with a `409`, and the run is investigated again; how the trace shows them | **Yes** |
| RJ3 | The "last 3 executions" half of `repeated_tool_failure` | **Yes** |
| RJ4 | `AnomalyType` + `repeated_step`; `metadata.may_repeat`; rules on running executions; an anomaly raised early also counts when the end of the run decides about an investigation; blocked tools no longer count as failures (D8) | **Yes**, the last one |
| RJ5 | `AnomalyType` + `run_limit_exceeded`; `config.limits`; more rules on running executions | No, but some flags come earlier |
| RJ7 | `AnomalyStatus` + `expected`; what the baseline leaves out; how severe a new tool is; fewer repeat investigations | **Yes** |
| RJ8 | `unexpected_pattern` also fires when a usual step is missing | No, but there are more `low` flags |
| RJ11 | `EventType` + `outcome.checked`; the outcome on a trace step; `AnomalyType` + `outcome_mismatch` | No |
| RJ13 | How a step shows that a limit blocked it, or would have | No |
| RJ14 | `AnomalyType` + `tool_limit` | No |
| RJ15 | Endpoints for the backtest and the suggestion | No |
| RJ16 | Replay with limits | No |

- **Tell the other developer before building a "Yes" row.** Their open branches may rely on how it works today.
- **Nothing compares the two halves automatically any more.** After each of these changes, try the page against a real backend.
- **A new enum value needs three things in the frontend, in the same PR:** its place in `types.ts`, its label and an example in
  the sample data. Once it is in `types.ts`, the typecheck asks for the label and `validate-fixtures` for the example. If it is
  forgotten in `types.ts`, no test notices. `expected` also needs an entry in the anomaly card's list of actions.
- **A new endpoint** (RJ15) also goes into the list in `backend/tests/test_openapi.py` and into `backend/scripts/api_docs.py`.
- **Migrations:** only one open PR at a time may add one. New anomaly types and statuses need none, because those columns are
  plain text. RJ2c (the number of the sweeper's event) and RJ11 (the outcome on a step) may need one, depending on their design.
- **`CLAUDE.md` and `PROJECT_PLAN.md` §7** would each need a line that points here. A Claude changes those two only when its
  human asks.

## 9. The demo this makes possible

With the scripted Refund Desk agent and the fake shop:
1. The agent works through its requests and reports that every refund was paid.
2. Ghostwatch flags one as critical. The shop has no booking for it, and both values are on screen.
3. A second run pays far too much for one order. Ghostwatch suggests a limit and shows what it would have done to the stored runs.
4. The line is added and the bad run is replayed in the sandbox. The call is blocked, and no money moves.

## 10. Known limits and risks

- **It won't be perfect.** Without a declared limit or check, no rule can know that a value is wrong or that a tool lied.
- **Our test agents are our own.** Before we quote a catch rate to anybody outside, it needs agents that we didn't write.
- **More flags can mean more noise.** RJ1 comes first so that every rule is measured before it is switched on.
- **Sweep cost:** every pass hashes all inputs of all running runs again. 100 runs with 500 steps each took 0.74 to 0.95 s in
  the trial. RJ5 adds sums to that and has to be measured.
- **Personal data:** outcome checks store real values from other systems. There are no rules yet for masking them, for who may
  see them or for when they are deleted. They are needed before anybody uses real data.
- **One flag per run and type:** a second loop in the same run isn't reported separately.
- **Not tested so far:** two backends sweeping at once, and any of this on `multiplayer`.
