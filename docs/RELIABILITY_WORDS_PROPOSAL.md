# Proposal: one set of words for checks and limits (RJ10, RJ11, RJ13, RJ17)

**Status: a proposal of 2026-12-29. Nothing here is built or agreed.** `RELIABILITY_PLAN.md` says that both sides agree on the
design of RJ17 before RJ10 and RJ13 are built, so that our SDK and the Claude Code hooks use the same words. This is a
suggestion for that, from Jayden's side. Once both agree, the result moves into the plan and this file goes.

## 1. Results of an outcome check

| Stored value | Dashboard | When |
|---|---|---|
| `match` | Checked: as reported | The system shows what the tool reported. Also a failed call that really did nothing |
| `mismatch` | Mismatch | The system shows something else: nothing, another value, or a booking although the call failed |
| `unknown` | Couldn't check | The check raised an error, took too long or never got its turn |
| no value | Not checked | The tool declares no check, or the call was blocked or served from a recording |

**Changed from the plan: `match` instead of `confirmed`.** The dashboard uses "Confirmed" for two other things already: a root
cause that a signature matched, and a request that the agent acknowledged. A third meaning on the same trace page would be
read as one of those. The plan's word for the anomaly and the signature, `outcome_mismatch`, stays.

## 2. Who compares

**The backend.** The SDK and the hooks only send what the check saw, and the backend decides `match` or `mismatch`:

```json
{"type": "outcome.checked", "payload": {
  "step_id": "stp_...", "check": "refund_is_booked", "answer": "seen", "expected": 45, "observed": 90}}
```

| `answer` | Meaning | Other fields |
|---|---|---|
| `seen` | The check found something | `expected` and `observed` |
| `nothing` | The check looked and found nothing | `expected` |
| `no_answer` | The check gave no answer | `reason`: `error`, `timeout` or `not_run`, and `error` for the first |

- The rule is then written and tested once, and both ways of connecting an agent can't drift apart.
- `nothing` is its own answer, because a check that found nothing and one that broke must never look alike.
- Numbers are compared as numbers: 45 and 45.0 match. The SDK sends a `Decimal` as a number, because `to_json` would make
  the text `Decimal('45')` of it, which matches nothing.
- For a call that failed, `expected` doesn't matter: anything seen is a mismatch.

## 3. Words for limits

| Word | Meaning |
|---|---|
| `max_value`, `max_calls`, `allowed_tools` | The kinds of limit, with the same names in Python and in a file |
| `observe` | The call runs, and its step records that the limit would have stopped it |
| `enforce` | The call doesn't run |
| `ToolLimitExceeded` | The error type of a stopped call. Like `SideEffectBlocked`, it's neither a tool failure nor an attempt (D8) |

What a step records, in `metadata.limit`, only if a limit was passed or couldn't be checked:

```json
{"kind": "max_value", "field": "amount", "limit": 200, "value": 50000, "mode": "enforce", "reason": "over"}
```

- `reason` is `over`, `not_allowed` or `unreadable`: the argument is missing or isn't a number. `unreadable` stops the call too.
- **Dashboard:** "Blocked by a limit" and "Over the limit, not blocked". "Blocked by a pause" stays as it is.
- The anomaly is `tool_limit` for both modes, as in the plan.

## 4. The open questions on RJ17

These are suggestions for Adit's side, which builds it. What they assume about hooks is what the plan says about them; it
wasn't tried.

1. **Where are limits declared?** In a file in the agent's project, next to the hook's settings and under version control. That
   keeps the point of D7: a limit is changed like code, and not through a dashboard without a login.
2. **What can be limited?** `max_calls` and `allowed_tools` work for every tool. `max_value` only works where the input has
   named fields. For a shell command it's refused when the file is read, with a clear message. It must not look as if it works.
3. **What if the hook fails?** Two separate hooks: recording never blocks, and the limit's own hook uses
   `onFailure: "block"`. It reads the file itself and doesn't need the listener for `max_value` and `allowed_tools`. Then a
   stopped listener doesn't block every tool.
4. **Who runs a check?** The local listener, after the session's last step and before it reports the end of the run. If it can't,
   it sends `no_answer` with `not_run`.
5. **The other ways in:** OpenTelemetry can carry `observe` at most. A tool that can't be checked shows "Not checked".

## 5. Sizes for what is left

M1's tasks show what the letters meant. Lines are added lines in the backend, SDK and demo, without docs and frontend:

| Size | Done so far | Code | Tests |
|---|---|---|---|
| S | RJ3, RJ6, RJ8, RJ9, RJ12 | 20 to 141 | 48 to 109 |
| M | RJ2c, RJ4, RJ5, RJ7 | 265 to 364 | 270 to 535 |
| M | RJ1, the bench: too small a guess, it was an L | 1039 | 70 |

| Task | Plan | Suggested | Why |
|---|---|---|---|
| RJ10 | M | M | Checks at the end, 10 s for all, the last call per input, nothing in replays |
| RJ11 | M | M | Smaller with section 2 settled. Needs a migration if the result gets a column of its own |
| RJ13 | M | **L** | Limits, two modes, `allowed_tools`, D8 and D9, and it has to work without the backend. Could be split: `max_value` with `enforce` first |
| RJ14 | S | S | |
| RJ15 | L | **two of M** | The backtest and the suggested limit are useful one without the other |
| RJ16 | S | S | |
| RJ17 | not sized | Adit's side | |

## 6. To decide

1. `match` instead of `confirmed` for checks?
2. The backend compares, not the SDK and the hooks?
3. The words for limits and the shape of `metadata.limit`?
4. RJ13 as L, and RJ15 in two parts?
5. For Adit's side: do the five answers in section 4 work with hooks as they really are?
