# Handoff — Jayden's backend session (committed, backend side only; durable status is in backend/PROGRESS.md)
## Decisions
- Contract v1.2 sandbox rule; `@gw.tool` without `side_effects` means True. No paid API calls: LLM_PROVIDER=rule_based everywhere; nothing may claim the demo used Fable. Adit confirmed v1.1 and v1.2 as on main (2026-11-18 UTC).
- Repo writes need gh's active account to be jayden-crypto; if not, tell Jayden, don't switch it. Every text read/write names UTF-8 (`PYTHONWARNDEFAULTENCODING=1 uv run pytest -q`).
- Scratch rehearsal: `backend/scripts/share_stack.py` keeps a `ghostwatch_demo` database and serves the API on 8001; point the frontend's NEXT_PUBLIC_API_BASE_URL at it. Never write in frontend/ (Adit's): build/run it in a temp worktree of origin/main, env vars inline.
- Handoff per side (#41, merged 8d71898). This file is committed and the repo is public: no secrets or personal details. Never write handoff-frontend.md.
- Multiplayer (Jayden's plan, 2026-12-21/22): share links with viewer/controller rights and unverified names; SSE + Postgres LISTEN/NOTIFY with polling as fallback; one controller link per run until leases exist (M2); demo data only; zero spend. v1 must keep working, so everything is additive.
- 2026-12-23: Jayden said to do our side as far as possible without Adit. Feature branches only, stacked (`feature/jayden-mp-sdk` → `-mp-control` → `-mp-share`), pushed as backup, no PRs, nothing into `jayden/backend` or `main` until Adit approves contract v1.3.
- Whether a run is still paused is decided in the SDK from the commands it received, never from the server's `control_state`, which follows the SDK's own late events. Lock order in the backend: execution, run_controls, interventions; the poll skips the first, so it must write `run_controls` only once per transaction (a second UPDATE re-checks the foreign key, waits for the execution row and deadlocks with ingestion).
- The demo never touches the database (a test enforces it), so the script that creates one and starts the servers is `backend/scripts/share_stack.py`. The scripted agent holds every refund after an instruction, because it cannot tell what the text covers.
## Done / settled
- v1 is finished and on `main`; #34 and every other issue are closed. History and evidence: backend/PROGRESS.md and DEMO_SCRIPT.md's log. v1 is preserved as tag `ghostwatch-v1` and `archive/*-v1`; never delete or rewrite them.
- Dev DB on 8000 (demo runs older than 7 days drop out of the window; reseed on demo day). Port 8000 may be held by an unrelated Docker app: never stop it.
## Declined / not done
- BOM tolerance in `.env`: not done. PROJECT_PLAN §11 step 3 not edited; the script follows what happens. Optional cleanup on Jayden's word only: the ghostwatch-run clone and its volume, the uv cache.
## Next step
- Backend M1 is built on `feature/jayden-mp-share`, with the changes Adit asked for on 2026-12-24 (PROGRESS "Contract change requests"). Draft v4 and its fixture files are with Jayden, outside the repo. Jayden approved v4 on 2026-12-24, including its one-off exception to CONTRIBUTING (the contract PR also carries Adit's types and our test_openapi/API.md commit). Verify that Adit approved both, and the branch rules, before anything else. Then follow the draft's "How it lands". Our commit in that PR: empty `DRAFT_V1_3`, teach test_openapi.py's row parser the 🎟️ rows and check them against the gateway's routes, and add the new endpoints to docs/API.md.
- Needs Jayden's explicit yes first: the public tunnel test (Tailscale Funnel) and downloading an Ollama model.
- Waits for Adit: everything in contract/, the `multiplayer` branch, ci.yml's `on:` block, CLAUDE.md/CONTRIBUTING.md edits, all of frontend/.
