# Demo script: two people steer one running agent

**Status: a draft for January 4, 2027.** Jayden and Adit haven't rehearsed it together yet. The v1 demo has its own script,
`DEMO_SCRIPT.md`.

**What was tried.** On 2026-12-29 the story below ran three times from start to end with the real agent, backend and pages on
one Mac, with a separate browser for each person, one of them the size of a phone. Every line under "On screen" is from those
runs. They used the night branch together with PRs that weren't merged yet (96, 99, 100, 104, 106, 108 and 110).

**What wasn't.** Those runs didn't use the tunnel, a real phone, two computers, or the start script with its own ports. All four
worked on 2026-12-26 and 27, with older code (`backend/PROGRESS.md`). So one full rehearsal through the tunnel, with both people,
has to come before January 4.

## What the audience should take away

1. You can stop a running AI agent before it does something that can't be undone.
2. You can tell it something, and see whether it has received and read it.
3. Several people can watch, one has control, and control can be handed over.
4. Afterwards it is on record who did what.

## Who does what

| Person | Has | Does |
|---|---|---|
| **Host** (suggested: Jayden, on the Mac that runs everything) | Terminal, dashboard, and the share page with the **controller** link | Starts the agent, talks, takes over control at the end |
| **Remote** (suggested: Adit, somewhere else) | The share page with the **controller** link | Joins first, so that they get control. Pauses and writes the instruction |
| **Guests** | The share page with the **viewer** link, on their phones | Watch |

The agent, "Refund Desk", works through 8 refund requests of a made-up shop. It is a script, not a real model: it can't
understand an instruction. Once it has one, it pays nothing more and leaves every request for approval. **The audience hears that
in step 1 without asking,** because nothing here may look like more than it is.

## Before anyone is watching

1. Turn every other VPN on the host off. Tailscale can't connect next to one.
2. Start everything, and keep this terminal open. **This opens the share page to the internet until the script stops, so it
   needs Jayden's yes each time.**

   ```bash
   cd backend && uv run python -m scripts.share_stack --tunnel
   ```

   Without `--tunnel` it only works on this computer. After the very first start, the public address can take a few minutes to
   be known.
3. **Do one complete run alone**, with "The demo" below. On the dashboard its "Anomalies" must say "None". `duration_spike` there
   means that the database has runs from the time when the agent was faster: let about 20 runs go through without anybody
   joining, or use the Mac that has them.
4. Open the dashboard on the host: `http://localhost:3000`.
5. Agree on a second way to talk to Remote, for example a phone call. The links go there as well.

## The demo

A run without a pause takes about 70 seconds. **While the agent is paused, that clock stands still, so do the talking then.** A
pause can last 10 minutes at most.

### 1. Start a run and let people in

**Host** does, in a second terminal:

```bash
cd demo && uv run python share_demo.py
```

It prints two links and waits, for an hour at most. Send the **controller** link to Remote first. When Remote has joined, open it
yourself too, and give the guests the **viewer** link.

**Say:** "This agent pays refunds for a made-up shop. To keep the demo the same length each time, a script stands in for the AI
model. The run, the pause and everything on this page are real. It hasn't started yet, and everybody with this link can watch."

**On screen:** Remote's page says "You have control." The host's says "Remote (name not verified) has control" and has the button
"Ask for control". The guests' says "You're watching with a viewer link." All three list who is here.

**Check before going on:** Remote has control, not you. Whoever joins first with the controller link gets it.

### 2. Let it start

**Host** presses Enter in the terminal.

**Say:** "It looks up an order, checks it against the shop's policy, and pays. We see each step as it happens."

**On screen:** the steps `look_up_order`, `assess_request`, `read_instructions` and `issue_refund` appear for the first request,
within a second of happening. The first refund is paid after about 10 seconds.

### 3. Stop it

**Remote** presses **Pause** about 10 seconds after the start.

**Say:** "Remote is in another place and has just stopped it. The agent finishes the step that it's in and stops before the next
one. That can take up to 8 seconds."

**On screen:** "Paused right before …", for everybody.

**If it says "Paused right before issue_refund":** this one refund is still paid after Resume, because the agent had already
decided it. It didn't happen in the rehearsals. Just say it.

### 4. Tell it something

**Remote** writes `Stop all refunds. Finance is checking them first.` and presses **Send instruction**.

**Say:** "It isn't a chat message that may or may not have arrived. We see each stage: sent, delivered, confirmed. 'Read' is still
open, because the agent is standing still."

**On screen:** Sent, Delivered and Confirmed turn green within about 2 seconds. Read stays grey.

### 5. Hand over control

**Host** presses **Ask for control**. **Remote** presses **Hand off to** with the host's name.

**Say:** "Only one person has control at a time. The others can ask for it."

**On screen:** Remote sees "… asked for control", with "Hand off to …" and "Not now". A second after the click, the host's page
says "You have control."

### 6. Let it go on

**Host** presses **Resume**.

**Say:** "Now it gets the instruction before it pays anything else. The script doesn't understand the text. Its rule is: once a
person has written something, pay nothing more and leave it to people. A real model could decide case by case."

**On screen:** "Read" turns green at once, or after about 7 seconds if the agent still has to finish its check of this request
first. From then on each request ends with `ask_for_approval` instead of
`issue_refund`. That takes about another minute, a good moment for questions.

### 7. What happened, and who did it

When the run has ended, the terminal lists it. From a rehearsal:

```
Refunded     : ORD-3101
For approval : ORD-3102 (instructed: "Stop all refunds. Finance is checking them first.")
...
Audit trail  : 3 intervention(s)
   1. Remote1: pause -> confirmed
   2. Remote1: instruct "Stop all refunds. Finance is checking them first." -> confirmed
   3. Host1: resume -> confirmed
```

**Host** opens the run on the dashboard (Executions, the newest one) and then its **Control** tab.

**Say:** "One refund was paid, seven are waiting for a person. And here is who did what, with the event that proves that the agent
did it. The names are what people typed, so it says 'not verified'."

**On screen:** "Who did what" lists the join, the pause, the instruction with its text, the handover and the resume.

**Don't press "Investigate" here.** Nothing went wrong in this run, and the report would say "Insufficient evidence to determine a
root cause", which sounds like a problem.

## If something goes wrong

All of these were tried with real runs, except the last three.

| What happens | What to do |
|---|---|
| You got control instead of Remote | Remote presses "Ask for control", you press "Hand off to …" |
| Remote's connection or browser is gone | After 30 seconds without a sign of them, "Take control" appears for the others on the controller link. The agent stays paused meanwhile |
| Somebody reloads the page | Nothing is lost. The same browser stays the same person |
| The page says that the connection is lost, or a request failed | Wait: it reconnects by itself. Then press "Try again" next to the request. A paused agent stays paused |
| "The agent hasn't checked for requests for at least …" (needs PR 104) | The agent's program has stopped or can't reach the backend. Look at its terminal. If it's gone, start a new run at step 1 |
| A link got into the wrong hands | On the run's dashboard page, "Share", revoke it. Everybody who joined with it is signed out at once. Then make a new one there |
| The run ended before anybody paused it | Start a new one. It takes a minute |
| The tunnel doesn't work | Stop the script, start it without `--tunnel`, and play Remote yourself in a second browser. A private window counts as another person |
| Nothing works | Show the v1 demo (`DEMO_SCRIPT.md`). It needs no network, but its own setup, so prepare it as well |

## Afterwards

Press Ctrl-C in the first terminal and wait for it to finish. It closes the tunnel, and warns if that may not have worked. This
must answer that nothing is served:

```bash
tailscale funnel status
```
