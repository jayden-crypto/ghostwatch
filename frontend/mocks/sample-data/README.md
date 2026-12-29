# Sample data

The example responses that the dashboard's mock mode, its unit tests and its end-to-end tests run on. They belong to
the frontend. The backend doesn't read them, so nothing notices by itself when a real response looks different.

They are one consistent snapshot of a small world, observed at **2026-11-14T18:00:00.000Z**: the same ids appear in
every file, so a link in one fixture resolves in another. `npm run validate-fixtures`
checks that.

## Naming

`<resource>.<operation>[.<variant>].json`. The `<resource>.<operation>` pair selects the type
(`frontend/scripts/fixture-types.ts`); the variant is free text. `executions.trace.<execution id>.json`
and `executions.events.<execution id>.json` exist for every execution in `executions.list.json`.

## Agents

| Slug | Health | Why |
|---|---|---|
| `invoice-processor` | failing | 9 executions, 1 open anomalies, id `agt_00000000000000000000000000000002` |
| `pr-reviewer` | idle | 0 executions, 0 open anomalies, id `agt_00000000000000000000000000000005` |
| `research-assistant` | degraded | 11 executions, 2 open anomalies, id `agt_00000000000000000000000000000001` |
| `support-triage` | healthy | 11 executions, 2 open anomalies, id `agt_00000000000000000000000000000003` |
| `ticket-digest` | failing | 11 executions, 5 open anomalies, id `agt_00000000000000000000000000000004` |

## Scenario executions

| Key | Agent | Status | Execution id | What it is |
|---|---|---|---|---|
| `token_spike` | research-assistant | completed | `exe_00000000000000000000000000000007` | The search API returned 24 full documents instead of 3 snippets. Payloads over 64 KB are stored as `_truncated` markers; token_spike and duration_spike (both high) fire. |
| `healthy` | research-assistant | completed | `exe_00000000000000000000000000000008` | The healthy research run of the demo: plan → web_search → parse_results → summarize. |
| `schema_change` | research-assistant | failed | `exe_0000000000000000000000000000000a` | The demo failure: web_search answers {data, meta} instead of {results}; parse_results raises KeyError: 'results'. |
| `replay_different_failure` | research-assistant | failed | `exe_0000000000000000000000000000000b` | Sandbox replay of `schema_change` after a first fix that was wrong: fails with TypeError, outcome different_failure. |
| `replay_fixed` | research-assistant | completed | `exe_0000000000000000000000000000000c` | Sandbox replay of `schema_change` after the parser fix: completes, outcome fixed. |
| `new_tool` | invoice-processor | completed | `exe_00000000000000000000000000000027` | A EUR invoice made the agent call convert_currency, a tool not in its baseline: unexpected_pattern (low). |
| `ghost_invoice` | invoice-processor | completed | `exe_00000000000000000000000000000028` | The demo ghost completion: validation is down, the agent swallows it, never calls submit_invoice and reports completed. ghost_completion (critical). |
| `replay_regressed` | invoice-processor | failed | `exe_00000000000000000000000000000029` | Sandbox replay of `ghost_invoice` after making the agent raise on a validation outage: it now fails, so the outcome rule says regressed. |
| `rate_limit` | support-triage | completed | `exe_00000000000000000000000000000048` | The knowledge base answers HTTP 429 twice, then succeeds: excessive_retries (medium). Has no investigation yet; the manual-investigation fixtures are for this run. |
| `replay_both_succeeded` | support-triage | completed | `exe_0000000000000000000000000000004b` | Live replay (authorized) of `rate_limit` after the knowledge base stopped rate limiting: every step is executed, outcome both_succeeded, and the two failed attempts are gone. |
| `slow` | support-triage | completed | `exe_00000000000000000000000000000049` | The knowledge base takes 3.5 s to answer: duration_spike (medium). |
| `running` | support-triage | running | `exe_0000000000000000000000000000004a` | Still running at fixture time: classify is done, retrieve_kb is in flight. It is controllable, and two people have joined it: see Multiplayer. |
| `fetch_failed` | ticket-digest | failed | `exe_00000000000000000000000000000063` | The ticket API answers HTTP 503 on all three attempts and the run fails: repeated_tool_failure (high) and excessive_retries (medium), both resolved. Its investigation itself failed. |
| `timed_out_1` | ticket-digest | timed_out | `exe_00000000000000000000000000000065` | fetch_tickets never answers; the sweeper marks the run timed_out: stale_execution (high, acknowledged). |
| `timed_out_2` | ticket-digest | timed_out | `exe_00000000000000000000000000000066` | Second hang in a row: stale_execution (high). |
| `timed_out` | ticket-digest | timed_out | `exe_00000000000000000000000000000068` | Third hang within the agent's last 10 runs: stale_execution and repeated_timeouts (both high). |
| `steered` | ticket-digest | completed | `exe_0000000000000000000000000000006b` | Somebody runs the digest by hand after the noon one hung, and a teammate steers it: paused, blocked, instructed, resumed. See Multiplayer. |
| `replay_same_failure` | ticket-digest | failed | `exe_00000000000000000000000000000069` | Sandbox replay of `fetch_failed`: fetch_tickets is the job's own retrieval step, so it runs for real; the ticket API still answers 503 and the run fails the same way. Outcome same_failure. |
| `replay_inconclusive` | ticket-digest | failed | `exe_0000000000000000000000000000006a` | Sandbox replay of `timed_out`: it gets past fetch_tickets, then reaches send_digest, a tool with side effects that the original never recorded. The sandbox blocks it (SandboxRecordingMissing) and the replay fails. The original timed out, so the outcome is inconclusive. |

Routine healthy runs that form the baselines:

- research-assistant: 6 runs, `exe_00000000000000000000000000000001` … `exe_00000000000000000000000000000006`
- invoice-processor: 6 runs, `exe_00000000000000000000000000000021` … `exe_00000000000000000000000000000026`
- support-triage: 7 runs, `exe_00000000000000000000000000000041` … `exe_00000000000000000000000000000047`
- ticket-digest: 4 runs, `exe_00000000000000000000000000000061` … `exe_00000000000000000000000000000067`

## Investigations

| File | Execution | What it shows |
|---|---|---|
| `investigations.get.confirmed.json` | `schema_change` | Root cause confirmed by signature `missing_key_in_upstream_output` |
| `investigations.get.ghost_completion.json` | `ghost_invoice` | Confirmed by signature `ghost_completion`, trigger `auto_anomaly` |
| `investigations.get.timeout.json` | `timed_out` | Confirmed by signature `timeout_in_step`; has an evidence gap (too few baseline runs) |
| `investigations.get.probable.json` | `token_spike` | Provider `fable`: two LLM hypotheses, one with a contradicting fact; root cause `probable` |
| `investigations.get.insufficient_evidence.json` | `replay_different_failure` | No signature matched and no hypothesis: `insufficient_evidence` |
| `investigations.get.no_problem_found.json` | `healthy` | Trigger `manual` on a run with nothing wrong in its record: `no_problem_found`. Not in `investigations.list.json`: it is from after this snapshot |
| `investigations.get.intervened.json` | `steered` | Trigger `manual`: one fact per intervention, with evidence of kind `intervention`; no root cause. Not in `investigations.list.json`: it is from after this snapshot |
| `investigations.get.failed.json` | `fetch_failed` | The investigation itself failed |
| `investigations.create.json`, `.get.queued`, `.get.running`, `.get.manual_result` | `rate_limit` | One manual investigation in the states a client polls through. Not in `investigations.list.json`: in this snapshot nobody has started it |

## Replays

One per outcome (`replays.get.<outcome>.json`), plus `pending`, `claimed` and `failed`.
`replays.get.fixed.json` is the demo: the sandbox replay of `schema_change` after the parser fix.
`replays.get.both_succeeded.json` is the only `live` replay and is authorized.

Every step of a replay execution carries `metadata.replay_source`, repeated in
`StepDiff.replay_source`. All three values appear:

- `recorded`: `web_search` in `fixed` and `different_failure`, served from the original's recording.
- `executed`: the agent's own steps everywhere; `summarize` in `fixed` (an LLM call the original never
  made); every step of the live replay.
- `blocked`: `send_digest` in `inconclusive`. It is a tool with side effects that the original never
  reached, so the sandbox does not run it: the step fails with `SandboxRecordingMissing` and so does
  the replay.

## Multiplayer (v1.3 and v1.4)

Two runs are controllable. Human actions are squeezed together; only their order matters. The names are fictional.

- **`exe_…4a` (`running`)** is being watched right now. "Dana" holds the controller link, "Sam" the viewer link. Dana's instruction is confirmed (event seq 4). Dana's pause has been delivered, but the agent is still inside `retrieve_kb`, so the state is `pause_requested`.
- **`exe_…6b` (`steered`)** is over. "Priya" took one pause back, paused again right before `send_digest`, sent an instruction and resumed. In between, the pause expired twice: once because Ghostwatch was unreachable for 5 s, once because it had lasted 20 s. The first `send_digest` failed with `SideEffectBlocked`, the second one went through.

| Files | What they show |
|---|---|
| `share_links.*` | The two links of `exe_…4a`. `revoke` is the answer if the viewer link were revoked at 18:00:00.000; the list is from before that. `create.viewer` has a `join_url`, as with a public origin configured; `create.controller` has none |
| `share.*` (without `share.stream.*`) | What Dana's page gets from the share API. `trace`, `events`, `control`, `control_changes` and `interventions` are equal to the files of `exe_…4a` on the main API |
| `share.stream.*` | The frames of three streams, with `after_ms` counted from the moment each opened: a live one, one opened after the end of `exe_…6b`, and Sam's when the viewer link is revoked |
| `control.get.*` | `exe_…4a` now, and with a request for control (`requested`); `exe_…6b` while paused, after the pause expired, while a resume is on its way, and at the end; an ordinary run (`not_controllable`) |
| `control.changes.*` | Who got control and how: `exe_…4a` now and later (`handed_over`, then `released`), and `exe_…6b` (`finished`) |
| `presence.get.*` | Who is here: `exe_…4a` now and later (`away`), and `exe_…6b` (`finished`) |
| `share.heartbeat.json` | The answer to Dana's own heartbeat at 18:00:00.000, so the lease is full again. `presence.get.json` is from just before it |
| `interventions.*` | The audit lists of both runs. `create.*` is how `POST` answers, always `sent` |
| `commands.list.json` | The poll with which the SDK of `exe_…4a` fetched the pause |

`control.get.paused`, `.pause_expired` and `.resume_requested`, and `interventions.create.*`, show a moment before the snapshot.

Four files show `exe_…4a` a little after it. "Omar" joins with a second controller link and asks for control at 18:00:01.400 (`control.get.requested`). Dana hands it over at 18:00:02.300. Omar then goes away: at 18:00:40.000 Omar still has control, but isn't here, so anybody with a controller link may take it (`presence.get.away`). Dana does at 18:00:48.900 (`control.changes.handed_over`), and gives control up at 18:01:10.000 (`control.changes.released`). Omar and the second link are not in the snapshot's other files.

## Things that are deliberately here

- `_truncated` payload markers: step inputs and outputs and the execution output of `token_spike`.
- Nested steps (`depth` 1): `summarize_batch` under `summarize` in the `ticket-digest` runs.
- A retried step: `retrieve_kb` attempts 1–3 in `rate_limit`; `fetch_tickets` in `fetch_failed`.
- `cost_usd` is `null` for `demo-llm-1` (no price) and set for the `ticket-digest` runs, at the
  backend's list price for `claude-haiku-5-5` (`backend/app/services/pricing.py`).
- Evidence of kind `event` (on the `ghost_completion` anomaly) and `metric` on the `slow` run's
  `duration_spike`. The backend's rules do not emit `event` at all, and `metric` only for `repeated_step`; the two are
  the only thing here the backend does not produce, and they exist so every `EvidenceKind` has an example.
- `anomalies.list.while_running.json` and `executions.trace.exe_0000000000000000000000000000004c.json`: a `support-triage`
  run that asks `retrieve_kb` the same question ten times and is flagged while it is still running: repeated_step and,
  because it declares `limits.max_steps`, run_limit_exceeded (both high).
  It is from after this snapshot, so it is in neither `executions.list.json` nor `anomalies.list.json` and has no events
  file. Mock mode opens its trace by id (`/executions/exe_0000000000000000000000000000004c`), moved to "now" like every
  running run; its Raw events tab says that there are none recorded. Both files were recorded from a real backend; only
  the ids and times were changed.
- `anomalies.list.outcome_mismatch.json`, `executions.trace.exe_0000000000000000000000000000002a.json` and its events: an
  `invoice-processor` run whose `submit_invoice` reported success, while its check found no such invoice (`outcome.checked`).
  Derived from a healthy run; the texts of its anomaly come from the backend's own rule.
- `executions.trace.exe_0000000000000000000000000000004e.json` and its events: a `ticket-digest` run that Ghostwatch timed
  out while `fetch_tickets` was slow. Its end and the start of `summarize` arrived afterwards, and the agent has not
  reported an end. **Written by hand** from the `timed_out` run, following "late events" in `docs/API.md`, and not
  recorded from a backend. It is in no list, and has no investigation, which a real one would have.
- `anomalies.list.expected.json`, and the trace and the investigation of `exe_0000000000000000000000000000004d`: an
  `invoice-processor` run that uses a tool with side effects for the first time (`unexpected_pattern`, high), which somebody
  then marked as `expected`. Recorded and left out of the lists in the same way.
- Anomaly statuses `acknowledged` and `resolved` (set through `PATCH /anomalies/{id}`).
- An empty page for each list endpoint and one file per error code.

## Changing them

They are changed by hand, in the PR that changes the page or the API. Check a change with
`cd frontend && npm run validate-fixtures && npm test`.
Titles, explanations, facts and signatures follow the backend's rule and report templates.

Where they came from:

- **Up to v1.2:** a story script in the frontend, retired with v1.3.
- **v1.3:** a script that played the two controllable runs against the real backend, with a fixed clock and fixed ids.
  - **As the backend answered:** links, sessions, control states, interventions, commands, hints, their errors, and the
    trace and events of `exe_…6b`. The link tokens are replaced by obviously fake ones.
  - **Put together by the script:** `share.stream.*`. Every `StreamHint` is a backend answer from that moment, but the
    event names and `after_ms` around them were not recorded from a stream.
  - **Calculated from the v1.2 files:** `executions.list`, `agents.*` and `stats.*`, for the one extra run.
  - **Kept from v1.2:** the trace and events of `exe_…4a`, plus one event. Its token totals (28) are kept too, although a
    live backend answers `null` until a run has ended (§5 rule 5).
- **v1.4:** written by hand from the old API contract, because no backend answered these requests yet. That is every
  `control.changes.*`, `presence.get.*`, `share.control_changes`, `share.heartbeat`, `control.get.requested`,
  `error.not_in_control` and every `control_requests`. In `investigations.get.intervened`, F1 to F6 and the rest of the report are
  what the backend answered for `exe_…6b`; F7 to F12, the id and the times are by hand. Compare them with the real answers once
  the backend has the rest of multiplayer M2.
