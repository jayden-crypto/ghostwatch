# Handoff — Jayden's backend session (committed, backend side only; durable status is in backend/PROGRESS.md)
## Decisions
- Contract v1.2 sandbox rule; `@gw.tool` without `side_effects` means True. No paid API calls: LLM_PROVIDER=rule_based everywhere; nothing may claim the demo used Fable. Adit confirmed v1.1 and v1.2 as on main (2026-11-18 UTC).
- Repo writes need gh's active account to be jayden-crypto; if not, tell Jayden, don't switch it. Every text read/write names UTF-8 (`PYTHONWARNDEFAULTENCODING=1 uv run pytest -q`).
- Scratch rehearsal: `backend/scripts/share_stack.py` keeps a `ghostwatch_demo` database and serves the API on 8001; point the frontend's NEXT_PUBLIC_API_BASE_URL at it. Never write in frontend/ (Adit's): build/run it in a temp worktree of origin/main, env vars inline.
- Handoff per side (#41, merged 8d71898). This file is committed and the repo is public: no secrets or personal details. Never write handoff-frontend.md.
- Multiplayer (Jayden's plan, 2026-12-21/22): share links with viewer/controller rights and unverified names; SSE + Postgres LISTEN/NOTIFY with polling as fallback; one controller link per run until leases exist (M2); demo data only; zero spend. v1 must keep working, so everything is additive. Nothing multiplayer goes into `jayden/backend` or `main` until both decide to merge `multiplayer`.
- Whether a run is still paused is decided in the SDK from the commands it received, never from the server's `control_state`, which follows the SDK's own late events. Lock order in the backend: execution, run_controls, interventions; the poll skips the first, so it must write `run_controls` only once per transaction (a second UPDATE re-checks the foreign key, waits for the execution row and deadlocks with ingestion).
- The demo never touches the database (a test enforces it), so the script that creates one and starts the servers is `backend/scripts/share_stack.py`. The scripted agent holds every refund after an instruction, because it cannot tell what the text covers.
## Done / settled
- v1 is finished and on `main`; #34 and every other issue are closed. History and evidence: backend/PROGRESS.md and DEMO_SCRIPT.md's log. v1 is preserved as tag `ghostwatch-v1` and `archive/*-v1`; never delete or rewrite them.
- Dev DB on 8000 (demo runs older than 7 days drop out of the window; reseed on demo day). Port 8000 may be held by an unrelated Docker app: never stop it.
## Declined / not done
- BOM tolerance in `.env`: not done. PROJECT_PLAN §11 step 3 not edited; the script follows what happens. Optional cleanup on Jayden's word only: the ghostwatch-run clone and its volume, the uv cache.
## Next step
- Contract v1.3: Jayden approved draft v4 on 2026-12-24, Adit on 2026-12-25 subject to three fixes (PROGRESS "Contract change requests"). Both agreed to the one-off exception for the contract PR, the `multiplayer` branch and its rules.
- Order: (1) `feature/jayden-mp-share` → `multiplayer`, needs Adit's review and Jayden's word to merge. (2) Then cut `contract/multiplayer` from `multiplayer`: contract text and fixtures, Adit's frontend commit, our test_openapi.py and docs/API.md commit; squash with both as co-authors. (1) is PR #61, CI green on Linux since 83e421f. (2)'s two backend-side commits exist on Jayden's machine only, tested (PROGRESS). Don't push them before (1) is merged: they would need a rebase, and force-pushing is not allowed. Verify how far it is with `git branch -a` and `gh pr list`.
- Adit's commit retires `build-fixtures.ts`. Adit also asked for a Scope line and a read-first pointer in CLAUDE.md, and for the plan in the repo: verify Jayden's answer before doing either.
- Needs Jayden's explicit yes first: the public tunnel test (Tailscale Funnel) and downloading an Ollama model.
