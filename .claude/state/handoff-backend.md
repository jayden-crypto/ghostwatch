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
- Merged into `multiplayer` on 2026-12-25, all approved by Adit: #61 (backend part, 75300ae), #62 (branch rules, plan, 4e3a5c1) and #63 (contract v1.3 with Adit's types, 13974c3). `multiplayer` is protected like `main`: a new push to an approved PR needs a new approval.
- J1 is done: Tailscale Funnel carries SSE (numbers and pitfalls in PROGRESS). Another VPN on the host must be off, and the free plan is for non-commercial use only. Funnel stays allowed for the tailnet until Jayden removes it; verify with `tailscale funnel status` that nothing is being served.
- Next: J7's rest and J8 wait for Adit's `/live` page and forwarder. Meanwhile M3's J13 (only `demo/`) or M2 (starts with a contract change, J9) can start; the plan leaves the order to Jayden.
- Needs Jayden's yes: Adit's two notes on #62 about CLAUDE.md (pull from `multiplayer` for multiplayer work; the plan changes only by a PR both approve), updating the plan's section 5 with J1's result, each new public tunnel, and downloading an Ollama model.
