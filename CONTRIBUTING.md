# Contributing to Ghostwatch

## Branches

| Branch | Purpose | Who pushes |
|---|---|---|
| `main` | Stable, integrated, demo-ready. Protected: PR + 1 approval required. | Nobody directly |
| `multiplayer` | Integration branch for multiplayer. PR + 1 approval, like `main`. | Nobody directly |
| `jayden/backend` | Jayden's integration branch | Jayden |
| `adit/frontend` | Adit's integration branch | Adit |
| `feature/<owner>-<topic>` | Optional short-lived branches cut from your integration branch | Owner |
| `feature/<owner>-mp-<topic>` | Multiplayer work, cut from `multiplayer` | Owner |
| `contract/<topic>` | Optional: a contract change to agree on before anybody builds it | Either |

Flow: `feature/*` → your integration branch → PR to `main` at sync points (T+12, T+29) and whenever a feature is complete and tested.

The owner in a branch name is whoever does the work. Both developers may change any part of the repo (`CLAUDE.md`, "Who works where").

## Pull requests
- One feature per PR, ideally under ~500 changed lines.
- Title: `[B5] Event ingestion and step derivation` (issue id in brackets).
- Description: what changed, how it was tested (commands and output), contract impact (`none` or what changed), screenshots for UI.
- The other developer reviews. Target turnaround: 30 minutes during work windows.
- The PR is green in CI before merge. Use squash merges.

## Commits
Conventional Commits: `feat(scope): ...`, `fix(scope): ...`, `test(scope): ...`, `docs: ...`, `chore: ...`. Reference issues with `Refs #N`.

## Labels
`backend`, `frontend`, `integration`, `bug`, `documentation`, `contract-change`, `priority: high`, `P0`, `P1`, `P2`.

## Changing the contract
The contract (`contract/`) says what crosses between frontend and backend, so that both halves fit. It is not there to slow anybody down: whoever needs a change makes it, without a separate request or PR.
1. Change `contract/API_CONTRACT.md` (with a row in its changelog) and the fixtures in the same PR as the code that needs it.
2. Keep both halves in step in that PR: the schemas in `backend/app/schemas/` and the types in `frontend/lib/api/types.ts`. CI checks the fixtures against both, so a mismatch fails.
3. Building only one half is fine. Say in the PR and in the other area's `PROGRESS.md` what is missing. Until it's there, the API returns an honest error or the UI says "Not implemented".
4. Label the PR `contract-change`, so that the other developer sees it. The usual one approval is enough.
5. Before you rename, remove or change the type of something that exists, tell the other developer: their open branches may still use it.

## Secrets
Never commit `.env*` (except `.env.example`), API keys, tokens or database dumps. If a secret is committed, rotate it immediately; removing it from git is not enough.

## Definition of "done" for any task
Acceptance criteria met · tests written and passing · no contract drift · PROGRESS.md updated · PR opened with test evidence.
