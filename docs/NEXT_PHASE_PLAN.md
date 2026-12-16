# Phase 1 Wrap-Up & Phase 2 Roadmap (`unified_server`)

> Handoff document closing **Phase 1 (3-Tier Plugin Runtime + AI QC Studio + Agent Workflow Setup)** and defining the concrete engineering backlog for **Phase 2 (Hardening, Contributor Plugin Ecosystem & Multi-DCC Expansion)**.
>
> For complete system architecture, runtime flows, and `file:line` references, see [`docs/ARCHITECTURE.md`](./ARCHITECTURE.md).

---

## 1. Phase 1 Wrap-Up — What Was Delivered

Phase 1 transformed `task_manager` from a flat monolithic prototype into a modular, local-first task platform:

- **3-Tier Plugin Runtime (`unified_server/core/`, `loader/`, `plugins/`):**
  - `server.py` reduced from 906 lines to a 163-line FastAPI lifespan bootstrapper.
  - Added `Context` (`@@store`/`@@isolate`/`@@intercept`), 5-state inertial `Fiber` lifecycle, LIFO `ctx.effect()`/`ctx.on_dispose()`, declarative `Reconciler` with `entries.yml` persistence, and 3-phase transactional HMR with rollback.
- **Core Task & Recovery Engine:**
  - Atomic YAML job persistence (`store.py`), 5-second crash-recovery & Maya auto-spawn `Reaper` (`reaper.py`), stdlib-only `maya_worker.py` with `start_if_spawned()` safety guard, Prism `handlers/playblast.py`, HTTP + WebSocket (`/ws`) dispatch, and optional `/mcp` endpoint with `MCP_READ_ONLY` store interception.
- **AI-Driven QC Engine & Web Frontends:**
  - AST pre-check (`validate_qc_source`), isolated `qc_staging` realm, mock-Maya dry-run + SHA-256 hash-pinned human approval (`StaleDryRunError`), Maya `handlers/qc_validate.py` SHA-256 verification, LiteLLM/OpenAI + offline-template generator, main dashboard (`/app`), and dedicated AI QC Studio (`/app/qc-studio.html`).
- **Engineering Workflow & Verification Harness:**
  - Added root `AGENTS.md`, DSH-native skills under `.dsh/skills/` (`poteto-mode`, `architect`, `blast-radius`, `tdd`, `interrogate`), and an isolated end-to-end verification skill (`.dsh/skills/verify-unified-server/` with `scripts/smoke_verify.py`).
  - Baseline verified: `39/39` non-env unit/integration tests pass (`pytest -k "not test_spawner_dry_run"`), and isolated `smoke_verify.py e2e` passes end-to-end (server startup, 19 active fibers, CLI submit, worker claim/heartbeat/complete, Reaper archive, `/ws` handshake, clean teardown).

---

## 2. Phase 2 Objectives

Phase 2 focuses on **three outcomes**:
1. **Production hardening** — eliminate every verified concurrency, safety, and transport bug uncovered in the Phase 1 audit.
2. **Contributor & plugin readiness** — make adding a server plugin, QC rule, or DCC handler a single-PR, zero-conflict, test-verified experience.
3. **Multi-DCC & real-time UI upgrade** — remove Maya-only assumptions in Reaper/liveness and wire real-time `/ws` updates into `/app` per [`docs/NewUI.md`](./NewUI.md).

---

## 3. Phase 2 Workstreams (Prioritized)

### Workstream A — Critical Bug & Safety Fixes *(Do First)*

| ID | Task | Code Location | Acceptance Criteria |
|---|---|---|---|
| **A1** | Fix WebSocket disconnect global requeue | `plugins/features/ws_dispatch.py:127-137` | Disconnecting one WS client requeues **only** `c.current_task_id`, never tasks running on other healthy HTTP/WS workers. Add regression test in `tests/test_server_plugins.py`. |
| **A2** | Fix `ws_dispatch.dispatch_pending()` claim stranding | `plugins/features/ws_dispatch.py:36, 55-76` | Align job iteration order with `store.claim()` (oldest-first) or add targeted `store.claim_task(task_id, ...)`; release claimed task immediately if `send_json` fails. |
| **A3** | Unify REST / WS / MCP hooks | `plugins/features/ws_dispatch.py:99-113`, `mcp_server.py:64,84` | WS `task_result` runs post-completion QC & `_server_qc_results` merge; MCP `submit_playblast` / `submit_job` trigger `qc_validate` wiring and `ws_dispatch.dispatch_pending()`. |
| **A4** | Harden QC safety & fix broken QC scripts | `plugins/providers/qc_engine.py`, `handlers/qc_validate.py:14-38`, `plugins/qc/` | Re-run `validate_qc_source()` + reload before `dry_run()`/`approve()`; block `Path.write_text`/`write_bytes`; allow `Exception` and `hasattr` in `_SAFE_BUILTINS`; fix or remove `camera_no_2d_pan_zoom.py`; gate `disable_pan_zoom_playblast.py` mutations on `auto_fix`. |
| **A5** | Fix `/ui` legacy links & handler cleanup | `templates/jobs.html:39-41`, `handlers/playblast.py:126-163`, `maya_worker.py:216-217` | `/ui` Retry/Cancel use `POST` (`fetch` + `await`); wrap `cmds.file(prompt=old_prompt)` in `try/finally`; invoke `cmds.quit` on Maya's main thread. |

---

### Workstream B — Contributor & Plugin Ecosystem Readiness

Goal: Any TD or engineer can clone the repo, add a plugin in one file + test, and have it load cleanly on every teammate's machine.

| ID | Task | Concrete Design Direction | Acceptance Criteria |
|---|---|---|---|
| **B1** | **Plugin auto-discovery / manifest** | Add declarative manifest or directory discovery for `plugins/features/*.py` and approved repo-bundled `plugins/qc/*.py` (e.g., `PLUGIN_ENTRY` metadata or `plugins/manifest.yml`) merged ahead of local `entries.yml` overrides. | Adding a new feature or committed QC rule requires **zero edits** to `config.py` and loads automatically after `git pull`. |
| **B2** | **External plugin directory support** | Allow configuring extra plugin/QC directories (via `config.json` / env var) and lift the `root_dir` path restriction in `HMRController.classify()` (`loader/hmr.py:63-66`). | Studio-specific plugins can live outside `unified_server/` and still participate in reconciliation and HMR. |
| **B3** | **Plugin contract test suite** | Ship reusable pytest contract tests verifying: (1) `apply()` + `stop()` leaks zero routes/tasks, (2) `maya_worker.py` and `handlers/*.py` import stdlib only, (3) every `plugins/qc/*.py` passes `validate_qc_source()`, (4) `ReadOnlyStoreProxy` covers every mutating `Store` method (allowlist read methods instead of denylisting mutators). | Contract suite runs in default `pytest` and catches leaks or sandbox drift automatically. |
| **B4** | **Contributor guide & starter templates** | Author `docs/PLUGIN_GUIDE.md` with copy-paste templates for: Provider plugin, Feature plugin, Server/DCC QC rule, and stdlib DCC Task Handler. | New contributor can ship a working plugin in <30 minutes without reading `core/` internals. |

---

### Workstream C — Multi-DCC Expansion & Real-Time UI

| ID | Task | Concrete Design Direction | Acceptance Criteria |
|---|---|---|---|
| **C1** | **App-aware liveness & spawner registry** | Replace hardcoded `maya.exe` liveness (`plugins/features/reaper.py:48`) and bare `pid_exists` fallback (`plugins/providers/liveness.py:38`) with a registry mapping `app_name` (case-insensitive) → process image(s) + optional spawner callback. | Non-Maya workers (`Unreal`, `Blender`, `Python`) run reliably without Reaper falsely requeuing them or trying to spawn Maya. |
| **C2** | **Auto-discovered DCC handlers** | Scan `unified_server/handlers/` in `maya_worker.py` (while keeping stdlib-only guarantee) so new handlers register automatically and report via `metadata.handlers` to `provider.task_catalog`. | Adding `handlers/fbx_export.py` exposes it to workers and `/task_types` without editing `maya_worker.py`. |
| **C3** | **Real-time WebSocket UI (`/app`)** | Upgrade `/app` (`frontend/app.js`) per [`docs/NewUI.md`](./NewUI.md) to subscribe to live `/ws` job/worker/Reaper events (keeping REST polling as reconnect fallback), plus status filters, search, and pagination. | Job state transitions appear in `/app` immediately without waiting for the 3-second poll interval. |
| **C4** | **Consistent timestamps & `app_name` matching** | Standardize ISO UTC timestamps across `store.py`, `reaper.py`, `client_registry.py`, and `ws_dispatch.py`; make `app_name` matching consistently case-insensitive. | Zero naive-vs-aware timestamp drift or case-mismatch claim failures. |

---

### Workstream D — Repository Hygiene & Clean Onboarding

| ID | Task | Acceptance Criteria |
|---|---|---|
| **D1** | Add `.gitignore` and untrack committed `__pycache__/*.pyc` files | `git status` stays clean after running the server or `pytest`. |
| **D2** | Fix packaging manifests | Move `httpx>=0.27` from `dev-dependencies` to runtime `dependencies` in `unified_server/pyproject.toml`; retire or align stale root `pyproject.toml` (currently pointing to nonexistent `TaskService`). |
| **D3** | Make `pytest` green out of the box | Mark `tests/test_spawner.py::test_spawner_dry_run` with `@pytest.mark.skipif(not os.environ.get("VSPROJECT"), ...)` so `uv run pytest` passes 100% on a fresh clone. |
| **D4** | Consolidate docs | Replace duplicated `README.md` / `README_v2.md` with one concise quickstart linking to `docs/ARCHITECTURE.md`, `docs/PLUGIN_GUIDE.md`, and `docs/NEXT_PHASE_PLAN.md`. |

---

## 4. Suggested Execution Order for Phase 2

1. **Sprint 1 — Clean Base & Critical Fixes (`D1–D3`, `A1–A5`):** Commit clean baseline, fix WS/QC/UI bugs with TDD regression tests, verify 100% green `pytest` + `smoke_verify.py e2e`.
2. **Sprint 2 — Plugin Ecosystem (`B1–B4`):** Ship plugin discovery/manifest, allowlist-based `ReadOnlyStoreProxy`, contract test suite, and `docs/PLUGIN_GUIDE.md`.
3. **Sprint 3 — Multi-DCC & Live UI (`C1–C4`, `D4`):** Add app-aware liveness/spawners, handler auto-discovery, `/app` WebSocket event stream, and consolidated README.

---

## 5. How to Execute Phase 2 with Project Skills

Every Phase 2 workstream maps directly to the `.dsh/skills/` installed in this repository:

- **Bug fixes (`A1–A5`):** Invoke `poteto-mode` (`bug-fix` playbook) + `tdd` (failing `pytest` test first, minimal fix on top).
- **Plugin discovery & multi-DCC design (`B1–B3`, `C1–C2`):** Start with `architect` to settle schemas and ownership before editing code, then `blast-radius` on `core/` / `loader/` / `store.py` changes.
- **Security-sensitive diffs (`A4`, `B3`):** Run `interrogate` for adversarial proof-based review before merging.
- **End-of-task sign-off:** Run `verify-unified-server` (`smoke_verify.py e2e`) and update `.dsh/skills/verify-unified-server/features/` as new features land.
