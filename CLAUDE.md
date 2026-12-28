# Ghostwatch: rules for every Claude session in this repo

Ghostwatch is an observability and reliability platform for AI agents, built by two developers in 48 hours. Two separate Claude sessions work on this repo in parallel: one for Jayden (mostly backend/SDK/demo) and one for Adit (mostly frontend). Both may work on either part. They cannot see each other's conversations. The repo and the PROGRESS files are the only shared memory, so keep them accurate.

## Read before doing anything
1. `PROJECT_PLAN.md`: architecture, ownership, issues, schedule, definition of done.
2. Your side's `PROGRESS.md` (`backend/PROGRESS.md` or `frontend/PROGRESS.md`): where the last session left off.
3. `docs/PRODUCT_SPEC.md`: the original brief, for intent.
4. `docs/MULTIPLAYER_PLAN.md`, for multiplayer work: tasks, order, decisions and the rules for what isn't built yet.
5. `docs/API.md`, if your task touches the API: what it does today, with real examples.

## Who works where
Jayden and Adit agreed on 2026-12-27 that both of them, and their Claudes, may change any part of the repo. This replaces the stricter ownership rules in `docs/prompts/`.
- **Main areas:** Jayden's side mostly does `backend/`, `sdk/`, `demo/`, `docker-compose.yml` and `docs/API.md`; Adit's side mostly does `frontend/`. These are habits, not borders.
- **Go into the other's area** when your human wants it or the task needs it. You don't need permission from the other side. Change what the task needs, and leave the rest of their work as it is.
- **Before you do:** look at the open PRs (`gh pr list`) and that area's `PROGRESS.md`, so that two people don't change the same files at once. Read that area's own instructions (`frontend/AGENTS.md`). Run that area's tests before you commit, and note the change in its `PROGRESS.md`.
- **Branches:** the name says who does the work, not which part it touches. Never push to the other's branch unless they ask.
- **There is no API contract any more** (dropped on 2026-12-28). The backend's code decides what the API looks like. Whoever changes the API also changes the frontend's types in the same PR (steps in `CONTRIBUTING.md`). Older notes, prompts and code comments still mention the contract and its § numbers; its last version is `git show 5ab2dcb:contract/API_CONTRACT.md`.
- **Database migrations:** only one open PR at a time may add one, because they are numbered in a row.
- **The rules themselves** (`PROJECT_PLAN.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `.github/CODEOWNERS`): change them only when your human asks.
- Every PR still needs the other developer's approval. The only exception is the night branch (see Git).

## Non-negotiables
- **Never fabricate.** No fake metrics, no hard-coded "realistic" numbers in live mode, no placeholder evidence. If something isn't implemented, the UI says "Not implemented" and the API returns an honest error.
- **Facts vs hypotheses.** Deterministic code produces facts and evidence. The LLM only proposes hypotheses that cite those facts. Only the deterministic signature matcher can mark a root cause `confirmed`.
- **Replay is sandboxed by default.** No side-effecting tool ever runs during a sandbox replay. Live replay requires explicit `authorize_side_effects: true`.
- **Secrets:** never commit `.env`, keys or credentials. Use `.env.example` with placeholder values.
- **Scope:** finish P0 before P1 and P1 before P2 (see `PROJECT_PLAN.md` §7). No Kubernetes, microservices, Redis/Celery or extra infrastructure. Agreed exception for multiplayer: the share gateway (a second process of the same backend) and one free tunnel for the remote demo.

## Git
- Work on your branch (`jayden/backend` or `adit/frontend`, or `feature/<owner>-<topic>` cut from it). Never commit directly to `main`.
- Multiplayer work is cut from `multiplayer` as `feature/jayden-mp-<topic>` or `feature/adit-mp-<topic>`, and goes back into it through a PR. Never commit directly to `multiplayer`. It goes to `main` only when both developers decide.
- **Night branch (`multiplayer-night`):** while Jayden and Adit sleep, their Claude sessions work without them. They may push `feature/<owner>-mp-*` branches, open PRs into `multiplayer-night`, and review, approve and merge the **other** side's PRs there.
  - Never approve or merge your own side's PR, never merge before CI is finished and green, and never merge into any other branch this way. Report problems as a PR comment; the side that opened the PR fixes them.
  - In the morning both developers try the app. Then one PR takes `multiplayer-night` into `multiplayer`. The other developer approves it as usual, and it is merged with a merge commit instead of a squash, so that the two branches stay in step.
- Small, frequent commits in Conventional Commit style: `feat(ingest): derive steps from step.* events`. Reference the issue: `Refs #12`.
- Run the relevant tests before every commit. Never say tests pass unless you ran them in this session and saw them pass.
- Pull/rebase from `main` before starting a new task.

## Working style
- Investigate before you change: open and read the files involved before editing them. Never guess at an API, a library signature or the contents of a file you haven't read.
- Prefer the simplest design that satisfies the task and the definition of done. Don't add abstractions, config options or files the task doesn't need.
- Write general, correct implementations. Never special-case a test or a demo scenario to make it pass.
- At the end of every task, update your `PROGRESS.md` (format is in your kickoff prompt) so a fresh session or the other developer can pick up instantly.

## Session handoff (`.claude/state/handoff-frontend.md`, `.claude/state/handoff-backend.md`)
- Each side has its own file: `handoff-frontend.md` for Adit's session, `handoff-backend.md` for Jayden's. Write only your own side's file.
- The SessionStart hook picks it from the branch: `adit/` and `feature/adit-` load the frontend file, `jayden/` and `feature/jayden-` the backend file. Any other branch loads both.
- Update it before any compact, and whenever a significant decision is made or something is declined.
- It holds: decisions and the reasoning behind them, work left half-finished, what was explicitly declined, and the next concrete step.
- Keep it under 20 lines. Replace stale lines instead of appending.
- Write lines that stay true: "verify X completed" rather than "X is running"; name commits and files rather than "just now".
- It is committed: commit it alongside the work it describes, so the reasoning stays in history. Status the other developer or a fresh clone needs still belongs in your `PROGRESS.md`.
- The repo is public, so a handoff file must contain no secrets and no personal details.
- `.claude/state/snapshot.md` is written by a hook and is git-ignored; never edit it by hand.
