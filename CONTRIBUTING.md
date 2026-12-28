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

Flow: `feature/*` → your integration branch → PR to `main` at sync points (T+12, T+29) and whenever a feature is complete and tested.

The owner in a branch name is whoever does the work. Both developers may change any part of the repo (`CLAUDE.md`, "Who works where").

## Pull requests
- One feature per PR, ideally under ~500 changed lines.
- Title: `[B5] Event ingestion and step derivation` (issue id in brackets).
- Description: what changed, how it was tested (commands and output), API changes (`none` or what changed), screenshots for UI.
- The other developer reviews. Target turnaround: 30 minutes during work windows.
- The PR is green in CI before merge. Use squash merges.

## Commits
Conventional Commits: `feat(scope): ...`, `fix(scope): ...`, `test(scope): ...`, `docs: ...`, `chore: ...`. Reference issues with `Refs #N`.

## Labels
`backend`, `frontend`, `integration`, `bug`, `documentation`, `priority: high`, `P0`, `P1`, `P2`.

## Changing the API
There is no contract to update or agree on first. The backend's code decides: `backend/app/schemas/` holds every request and response shape, and `/docs` on a running backend shows them. Whoever needs a change makes it, in one PR:
1. Change the backend and its tests. A new endpoint also goes into the list in `backend/tests/test_openapi.py`, which says whether it needs the ingestion key, and into `backend/scripts/api_docs.py`, which generates `docs/API.md`.
2. Change the types in `frontend/lib/api/types.ts`, and the sample data in `frontend/mocks/sample-data/` if mock mode should show it. **Nothing compares the two halves automatically:** the frontend's tests run on the sample data and pass even if the backend answers something else. So try the page against a real backend.
3. Building only one half is fine. Say in the PR and in the other area's `PROGRESS.md` what is missing. Until it's there, the API returns an honest error or the UI says "Not implemented".
4. Before you rename, remove or change the type of something that exists, tell the other developer: their open branches may still use it.

Until 2026-12-28 an API contract with version and section numbers did this job. Comments such as "contract §14" refer to its last version: `git show 5ab2dcb:contract/API_CONTRACT.md`.

## Secrets
Never commit `.env*` (except `.env.example`), API keys, tokens or database dumps. If a secret is committed, rotate it immediately; removing it from git is not enough.

## Definition of "done" for any task
Acceptance criteria met · tests written and passing · the frontend's types match the API · PROGRESS.md updated · PR opened with test evidence.
