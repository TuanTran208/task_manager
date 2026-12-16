# Studio Task Manager (`task_manager`) — Agent Instructions

Local-first, crash-resilient background task manager for Maya/Prism/DCC pipelines. Active runtime code lives under `unified_server/`.

## Commands

Run from `unified_server/`:

- **Tests:** `.\.venv\Scripts\python.exe -m pytest tests/ -v`
  - Note: `tests/test_spawner.py::test_spawner_dry_run` checks the live shell environment and fails when `VSPROJECT` is unset. Exclude with `-k "not test_spawner_dry_run"` when running without studio env vars, or set `VSPROJECT` explicitly.
- **Dev server (safe local mode):**
  ```powershell
  $env:UNIFIED_NO_SPAWN = "1"
  .\.venv\Scripts\python.exe server.py
  ```
- **Fake worker / CLI submitter:** `.\.venv\Scripts\python.exe test_worker.py` and `.\.venv\Scripts\python.exe submit_job.py --batch 3`

## Architectural Invariants

1. **Zero external dependencies in `unified_server/maya_worker.py`.** It runs inside Maya's embedded Python using stdlib only (`urllib`, `json`, `os`, `threading`, etc.). Never import FastAPI, Pydantic, httpx, or `unified_server` server packages into it.
2. **Three-tier plugin runtime (`unified_server/`):**
   - `core/` (Tier 1): `Context`, `Fiber` 5-state lifecycle (`INACTIVE → LOADING → ACTIVE → UNLOADING → FAILED`), LIFO `ctx.effect()` / `ctx.on_dispose()`.
   - `loader/` (Tier 2): `Reconciler` incremental diffing and 3-phase transactional `HMRController` with syntax-error rollback.
   - `plugins/providers/` & `plugins/features/` (Tier 3): Declare `NAME`, `PROVIDES`, `INJECT`, and register cleanups via `ctx.on_dispose(...)`.
3. **QC plugin safety (`plugins/providers/qc_engine.py`):** Candidate QC rules must pass static AST validation (`validate_qc_source`), run in `qc_staging` before promotion, and bind `approve()` to the dry-run SHA-256 hash (`StaleDryRunError` on drift).
4. **Known repo quirks:** Root `pyproject.toml` still references legacy `TaskService`/`prism_task_service`; active dependencies and pytest config are in `unified_server/pyproject.toml`.

## Engineering Principles (distilled from `pstack`)

- **Laziness & Subtract Before You Add:** Bias toward deletion and the smallest change that solves the problem. Remove dead code, duplicate paths, and one-caller wrappers before adding structure.
- **Model the Domain & Boundary Discipline:** Validate external inputs strictly at boundaries (REST, WebSocket, MCP, AI-generated QC code, YAML persistence). Keep internal `core/`, `store`, and `reaper` logic clean and typed.
- **Make Operations Idempotent & Separate Shared State:** `store.py` (atomic YAML writes), `reaper.py` (5s loop), `ws_dispatch.py`, and `hmr.py` run amid crashes and retries. Operations must converge safely on partial reruns; avoid shared mutable state where separation works.
- **Fix Root Causes & Prove It Works:** Trace symptoms to the first wrong transition before patching. Verify against the real artifact (live server/worker/tests via the `verify-unified-server` skill), never "it compiles" or mocks alone.
- **Test Behavior, Not Implementation:** Assert observable API, YAML state, and lifecycle outcomes so refactors don't break tests and real regressions do.
- **Migrate Callers Then Delete Legacy APIs:** When reshaping an internal interface, update all callers and remove the old API in the same wave.
- **Encode Lessons in Structure:** Turn recurring mistakes into `pytest` tests, Pydantic models, AST rules, or lint checks rather than longer prose.

## Available Project Skills (`.dsh/skills/`)

- `poteto-mode` — Structured playbooks (`feature`, `bug-fix`, `refactoring`, `runtime-forensics`, `investigation`).
- `architect` — Settle data shapes, signatures, and module boundaries before cross-file code changes.
- `blast-radius` — Find non-obvious breakage beyond grep and prove the key safety fact by running code.
- `tdd` — Failing-test-first workflow for bugs with a fast local `pytest` path.
- `interrogate` — Adversarial review where only findings proven by an actual run survive.
- `verify-unified-server` — Isolated live launch, doctor check, end-to-end feature verification, and cleanup.
