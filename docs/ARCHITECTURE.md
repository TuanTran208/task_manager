# Studio Task Manager (`unified_server`) — System Architecture & Engineering Reference

> Grounded directly in the active codebase under `unified_server/` (Python 3.10+, FastAPI, Uvicorn, Pydantic v2, `ruamel.yaml`, `psutil`, optional `fastmcp`). Every mechanism below cites its owning `file:line`.

---

## 1. Overview & Evolution

**Studio Task Manager** is a local-first, crash-resilient background job runner for VFX/animation DCC pipelines (primarily Maya + Prism, with extensible task schemas for Unreal/Python). An artist submits playblast or QC validation work from Prism, the web dashboard, a CLI script, or an MCP client; the server persists state atomically to YAML, auto-launches a headless/dedicated Maya worker if needed, monitors liveness and leases on a 5-second loop, runs post-task QC checks, and sends Windows 11 toast notifications with plain-text reports.

### How the codebase evolved
1. **Legacy `TaskService` + `server_side` prototype:** Separate REST/YAML `prism_task_service` and a WebSocket `ConnectedClient` prototype (legacy references still sit in root `pyproject.toml`).
2. **v1 Baseline (commit `a3cad6aa`):** Consolidated into a flat 906-line `unified_server/server.py` containing all routes, WebSockets, MCP setup, and inline dashboard HTML alongside `store.py`, `reaper.py`, `spawner.py`, and `maya_worker.py`.
3. **Current 3-Tier Plugin Architecture + AI QC Studio:** `unified_server/server.py` shrank from **906 → 163 lines** into a thin lifespan bootstrapper. Capabilities moved into a custom 3-tier runtime (`core/`, `loader/`, `plugins/`), adding reversible plugin hot-toggling, 3-phase transactional HMR with rollback, an isolated `qc_staging` realm, an AI-driven QC rule generator and studio UI (`/app/qc-studio.html`), and a main web dashboard (`/app`).

---

## 2. Feature Inventory

| Domain | What It Provides | Primary Code Owners |
|---|---|---|
| **Local-First Job Queue & YAML Store** | One YAML file per job (`jobs/<id>.yml`), atomic `.tmp` + `os.replace` writes, `jobs/archive/` archival, `workers.yml` worker/spawn registry, FIFO claiming, retry/cancel/delete. | `unified_server/store.py` |
| **Crash Recovery & Auto-Spawner (Reaper)** | 5-second background loop (`asyncio.to_thread`): requeues tasks from dead PIDs or expired leases, enforces `max_attempts`, auto-launches Maya via `VsRunner.bat` with consecutive failure caps, detects stalls/idle workers, writes `.txt` reports, fires Windows 11 toasts, and archives finished jobs. | `unified_server/reaper.py`, `spawner.py`, `liveness.py`, `notify.py`, `plugins/features/reaper.py` |
| **Zero-Dependency Maya Worker & Handlers** | Stdlib-only Py2/Py3 polling worker (`maya_worker.py`) executing handlers on Maya's main thread via `maya.utils.executeInMainThreadWithResult`, auto-detecting Prism Core, guarding interactive sessions via `start_if_spawned()`, plus real `playblast` and SHA-256-verified `qc_validate` handlers. | `unified_server/maya_worker.py`, `handlers/playblast.py`, `handlers/qc_validate.py` |
| **Dual Worker Transport (HTTP + WebSocket)** | HTTP polling (`POST /workers/register`, `/tasks/claim`, `/heartbeat`, `/complete`) for stdlib DCC workers, plus real-time `WS /ws` push dispatch and unified `ClientRegistry` observability. | `plugins/features/job_routes.py`, `plugins/features/ws_dispatch.py`, `plugins/providers/client_registry.py` |
| **3-Tier Plugin Runtime & Transactional HMR** | `Context` (`@@store`/`@@isolate`/`@@intercept`), 5-state inertial `Fiber` lifecycle, LIFO `ctx.effect()`/`ctx.on_dispose()`, declarative `Reconciler` + `entries.yml` persistence, live `/plugins` toggle/reload API, and 3-phase HMR with `SyntaxError`/init rollback. | `core/{context,effect,fiber}.py`, `loader/{reconciler,hmr,interceptors}.py`, `plugins/features/plugin_admin.py` |
| **AI-Driven QC Engine & Staging Pipeline** | Static AST safety guard (`validate_qc_source`), isolated `qc_staging` realm with read-only/no-op interceptors, mock-Maya server-side dry-run, SHA-256 hash-pinned human approval (`StaleDryRunError` on drift), post-playblast server QC, Maya DCC `qc_validate` execution, and OpenAI/LiteLLM + offline-template AI rule generator with SSO support. | `plugins/providers/qc_engine.py`, `plugins/providers/qc_ai_generator.py`, `plugins/features/qc_routes.py`, `plugins/qc/` |
| **Web Dashboards (4 UIs)** | `/app` (main dashboard: schema-driven job submitter, QC checklist, job board, QC log inspector), `/app/qc-studio.html` (AI QC chat, iterative refinement, dry-run, test scene, approval library), `/dashboard` (lightweight ops table), and `/ui` (toggleable legacy Jinja2 board). | `frontend/{index.html,app.js,qc-studio.html,qc-studio.js,styles.css}`, `templates/jobs.html` |
| **Optional AI MCP Endpoint** | Streamable HTTP `/mcp` via `FastMCP` exposing 9 job/worker tools + 5 staging/inspection QC tools (deliberately omitting `approve`), with `MCP_READ_ONLY=1` enforced by the `read_only_store` interceptor. | `plugins/features/mcp_server.py`, `loader/interceptors.py` |
| **CLI & Diagnostic Utilities** | `submit_job.py` (submit, batch, list, status, watch, retry, cancel, delete), `test_worker.py` (Maya-less fake polling worker), `maya_check.py` (Script Editor connectivity check), `test_server.bat`. | `unified_server/{submit_job,test_worker,maya_check}.py` |

---

## 3. Server Architecture (Three-Tier Hierarchy)

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ Bootstrap: server.py (FastAPI lifespan) + config.py (Settings & tree)   │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    │ creates root Context, Reconciler, HMR
┌───────────────────────────────────▼─────────────────────────────────────┐
│ Tier 2 — Loader & Live Operations (loader/)                             │
│  • Reconciler (reconciler.py): flattens EntryConfig tree, merges        │
│    entries.yml overrides, 3-color DFS cycle check + topo sort, diffs    │
│    entries incrementally (started/recreated/enabled/reloaded/removed)   │
│  • HMRController (hmr.py): 3-phase SHA-256 poller (classify -> reverse  │
│    import closure -> transactional sys.modules reload + rollback)       │
│  • Interceptors (interceptors.py): read_only_store, noop_spawner,       │
│    noop_notifier proxies applied transparently at Context resolution    │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    │ mounts fibers via root_ctx.use(...)
┌───────────────────────────────────▼─────────────────────────────────────┐
│ Tier 1 — Spatiotemporal Runtime Primitives (core/)                      │
│  • Context (context.py): @@store[(name, realm)], @@isolate, @@intercept │
│    + __getattr__ guard (UndeclaredServiceError / InactiveFiberError)    │
│  • Fiber (fiber.py): 5-state inertial machine (INACTIVE -> LOADING ->   │
│    ACTIVE -> UNLOADING -> FAILED), serialized via _inertia Task chain   │
│  • Effect (effect.py): execute() (sync/async fn & gen) + LIFO disposal  │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    │ publishes/consumes typed capabilities
┌───────────────────────────────────▼─────────────────────────────────────┐
│ Tier 3 — Domain Plugins (plugins/)                                      │
│  • Providers (9 + 2 staging): store, liveness, spawner, notifier,       │
│    client_registry, http_app, task_catalog, qc_engine, qc_ai_generator  │
│    + isolated group.qc_staging (store + qc_engine in "qc_staging" realm)│
│  • Features (7): reaper, ws_dispatch, job_routes, qc_routes,            │
│    plugin_admin, legacy_ui, mcp_server                                  │
│  • QC Rules (plugins/qc/): playblast_output_qc + proposed/promoted rules│
└─────────────────────────────────────────────────────────────────────────┘
```

### Default Entry Tree (`config.py:92-254`)

`build_default_entries()` declares 18 top-level entries (17 leaves + 1 group `group.qc_staging` with 2 children = **19 flattened fibers**):

| Entry ID | Module (`url`) | `PROVIDES` | `INJECT` (`*` req / `?` opt) | Realm / Stage | Dynamic Controls & Interceptors |
|---|---|---|---|---|---|
| `provider.store` | `plugins.providers.store` | `store` | — | `default` / `production` | Data at `settings.data_dir` |
| `provider.liveness` | `plugins.providers.liveness` | `liveness` | — | `default` / `production` | PID + image-name checks |
| `provider.spawner` | `plugins.providers.spawner` | `spawner` | — | `default` / `production` | `disabled` when `UNIFIED_NO_SPAWN=1` |
| `provider.notifier` | `plugins.providers.notifier` | `notifier` | — | `default` / `production` | Windows 11 toast + report writer |
| `provider.client_registry` | `plugins.providers.client_registry` | `client_registry` | `liveness*` | `default` / `production` | Spawns 5s dead-client reaper task |
| `provider.http_app` | `plugins.providers.http_app` | `http_app` | — | `default` / `production` | Mounts `/app` static frontend |
| `provider.task_catalog` | `plugins.providers.task_catalog` | `task_catalog` | — | `default` / `production` | Dynamic `TASK_TYPES` service broker |
| `provider.qc_engine` | `plugins.providers.qc_engine` | `qc_engine` | — | `default` / `production` | Attaches `QCPluginManager` (`attach_manager=True`) |
| `provider.qc_ai_generator` | `plugins.providers.qc_ai_generator` | `qc_ai_generator` | — | `default` / `production` | LiteLLM/OpenAI + offline fallback |
| `provider.store.qc_staging` | `plugins.providers.store` | `store` | — | `qc_staging` / `staging` | Child of `group.qc_staging` (`data_dir/realm_qc_staging`) |
| `provider.qc_engine.qc_staging` | `plugins.providers.qc_engine` | `qc_engine` | — | `qc_staging` / `staging` | Child of `group.qc_staging` (no manager) |
| `feature.reaper` | `plugins.features.reaper` | `reaper` | `store*`, `liveness*`, `notifier*`, `spawner?` | `default` / `production` | Disabling `provider.spawner` disables spawn gate cleanly |
| `feature.ws_dispatch` | `plugins.features.ws_dispatch` | `ws_dispatch` | `http_app*`, `store*`, `client_registry*` | `default` / `production` | Mounts `WS /ws` |
| `feature.job_routes` | `plugins.features.job_routes` | — | `http_app*`, `store*`, `client_registry*`, `liveness*`, `task_catalog*`, `ws_dispatch?`, `qc_engine?` | `default` / `production` | Core REST + `/dashboard` |
| `feature.qc_routes` | `plugins.features.qc_routes` | — | `http_app*`, `qc_engine*`, `store*`, `task_catalog*`, `ws_dispatch?`, `qc_ai_generator?` | `default` / `production` | `/qc/*` endpoints |
| `feature.plugin_admin` | `plugins.features.plugin_admin` | — | `http_app*` | `default` / `production` | `/plugins` inspection, toggle, reload |
| `feature.legacy_ui` | `plugins.features.legacy_ui` | — | `http_app*`, `store*` | `default` / `production` | `/ui` Jinja2 job board |
| `feature.mcp_server` | `plugins.features.mcp_server` | — | `http_app*`, `store*`, `client_registry*`, `liveness*`, `task_catalog*`, `qc_engine?` | `default` / `production` | `disabled` when `ENABLE_MCP!=1`; `intercept=["read_only_store"]` when `MCP_READ_ONLY=1` |
| `qc.playblast_output_qc` | `plugins.qc.playblast_output_qc` | — | `qc_engine*` | `default` / `production` | Built-in server QC rule (undeletable) |

---

## 4. How the Code Works (Subsystem Flows)

### 4.1 Startup, Dependency Choreography & Transactional HMR

1. **Bootstrap (`server.py:40-160`):** `main()` loads `Settings` (`defaults -> %LOCALAPPDATA%\Prism\unified_task_service\config.json -> env overrides` at `config.py:68-89`), configures `service.log` (redirecting `None` stdio under `pythonw.exe`), and calls `create_app(..., enable_hmr=(UNIFIED_HMR=="1"))`.
2. **Lifespan reconciliation (`server.py:87-115`):** FastAPI's `lifespan` builds the default `EntryConfig` tree, merges persisted overrides and dynamic promoted QC entries from `entries.yml` (`reconciler.apply_overrides`, `loader/reconciler.py:224-245`), and runs `await reconciler.reconcile(...)`:
   - Removes deleted entries in reverse `_order`.
   - Imports enabled modules and runs 3-color DFS (`_detect_cycles_and_sort`, `loader/reconciler.py:248-296`) to catch circular dependencies and start providers before consumers.
   - Applies minimal per-entry diffs (`started`, `recreated`, `enabled`, `reloaded_config`, `unchanged`).
3. **Fiber lifecycle & LIFO disposal (`core/fiber.py:151-265`, `core/effect.py:41-103`):**
   - Every `start()`, `stop()`, and `reload()` chains onto `Fiber._inertia` (`core/fiber.py:151-164`), preventing overlapping async transitions.
   - `ctx.set()`, `ctx.effect()`, `ctx.on_dispose()`, and `ctx.spawn_task()` prepend inverses at index `0` (`core/fiber.py:125-127`), so `dispose_all()` tears down resources in strict **LIFO** order and isolates individual cleanup errors (`core/effect.py:89-103`).
   - When a provider stops, `Fiber._do_stop()` drains all watching dependents (`keep_watching=True`) **before** disposing its own resources (`core/fiber.py:259-261`). When an optional provider disappears, `_restart_optional_dependents()` restarts consumers with `None` (`core/context.py:167, 263-283`).
   - Guarded attribute access (`ctx.<name>` via `__getattr__`, `core/context.py:306-335`) raises `UndeclaredServiceError` for undeclared keys and `InactiveFiberError` outside `LOADING`/`ACTIVE` (committed) states.
4. **3-Phase Transactional HMR (`loader/hmr.py:54-250`):**
   - **Classify:** Maps changed `.py` paths under `plugins/` or `plugins/qc/` to module names (`hmr.py:54-85`).
   - **Detect:** Builds a reverse-import graph across loaded `plugins.*` modules in `sys.modules` and runs BFS to find all affected entries (`hmr.py:88-144`).
   - **Transactional reload + rollback (`hmr.py:147-250`):** Under `self._lock`, snapshots `sys.modules` and `fiber.spec`, stops affected fibers in reverse order, evicts modules + unlinks `.pyc` caches (`__cached__`), re-imports all modules upfront, and reloads fibers. Any `SyntaxError`, `ImportError`, or `FiberState.FAILED` unwinds new fibers, restores the exact prior `sys.modules` objects and `PluginSpec`s, and restarts the previous version cleanly.

---

### 4.2 Job & Task Lifecycle, YAML Persistence & the 5-Second Reaper

#### On-Disk Persistence (`store.py:54-115`)
- Active jobs live at `<data_dir>/jobs/<YYYYMMDD_HHMMSS_6hex>.yml`; completed/cancelled jobs move to `jobs/archive/<id>.yml`.
- All public methods hold `threading.RLock` (`store.py:68`). Writes serialize with `ruamel.yaml.YAML(typ="safe")` to `<file>.tmp` and swap atomically via `os.replace()` (`store.py:54-58`). Reads tolerate missing or corrupt files (`_load`, `store.py:41-51`).
- `workers.yml` stores `{"workers": {"<pid>": {...}}, "spawning": {"<app>": {"job_id": ..., "since": ...}}}` with string PID keys normalized back to `int` on read (`store.py:367, 391, 397`).

#### State Machine (`store.py:22-23, 177-355`)
```text
Task: pending ─(claim)─► running ─(complete ok=True)──► done
         ▲                  │    ─(complete ok=False)─► failed ─(retry_failed)─► pending (attempts=0)
         │                  ├─(requeue_dead, attempts < max)──► pending
         │                  ├─(requeue_dead, attempts >= max)─► failed
         │                  └─(requeue_dead, job cancelled)───► cancelled
         ├─(cancel_job)─► cancelled
         └─(fail_job)───► failed

Job:  pending ─(claim)─► running ─(requeue_dead, 0 running & >=1 pending)─► pending
         │                  │
         ├─(cancel_job)─────┼─► cancelled
         ├─(fail_job)───────┼─► failed
         └─(Reaper finish_job_if_complete when all tasks terminal)─► done | failed | cancelled
      [terminal & 0 running tasks] ─(archive_job)─► jobs/archive/<id>.yml
```

#### Reaper 5-Second Loop (`reaper.py:64-281`, `plugins/features/reaper.py:22-61`)
`feature.reaper` runs `reaper.startup()` synchronously on load, then loops `await asyncio.to_thread(self.tick)` every `reaper_sec` (default 5s). Each `tick()` runs six stages in order:
1. **`_requeue_dead()` (`reaper.py:127-135`):** Calls `store.requeue_dead(now, alive)`. Tasks with dead worker PIDs or expired leases (`lease_min=15`) requeue to `pending` (or `failed` at `max_attempts=2`), log a `"requeued"` event, and trigger a crash toast.
2. **`_clear_stale_spawning()` (`reaper.py:137-166`):** Clears `workers.yml["spawning"][app]` once a new worker registers (`registered >= since`), the owning job leaves the active set (deleted/cancelled/finished), or `spawn_wait_min` (10m) elapses.
3. **Snapshot (`reaper.py:71-72`):** Loads all active (unarchived) jobs in oldest-first FIFO order.
4. **`_spawn_gate(active)` (`reaper.py:168-221`):** Skipped when `provider.spawner` is disabled or `UNIFIED_NO_SPAWN=1`. For each pending `app_name` with no alive worker and no active `spawning` lock:
   - Counts consecutive `"spawn_started"`/`"spawn_failed"` events since the latest task start, requeue, or retry (`_effective_spawn_attempts`, `reaper.py:109-120`).
   - At `spawn_attempts_max` (default `3`), fails the job (`"Maya could not start"`), writes `<job_id>.txt`, and sends a toast.
   - Otherwise invokes `spawner.spawn_maya()` (`spawner.py:18-54`), launching `[vsrunner, project, vsmaya]` with `CREATE_NEW_PROCESS_GROUP` and stamping `UNIFIED_SPAWNED_BY_SERVER=1`, `UNIFIED_TASK_JOB_ID`, and `PRISM_TASK_SERVICE_URL`.
5. **`_stall_checks(active)` (`reaper.py:223-260`):** Fires one-shot toasts (`"stall_notified"`, `"idle_notified"`) when a running task or an idle alive worker exceeds `stall_notify_min` (60m).
6. **`_finish_jobs(live)` (`reaper.py:262-281`):** Calls `store.finish_job_if_complete(job_id)`, writes `<data_dir>/reports/<job_id>.txt` (`notify.py:86-95`), sends a summary Windows 11 toast with `"Open report"` / `"Job board"` buttons (`notify.py:10-69`), and archives the YAML to `jobs/archive/`.

---

### 4.3 Maya Worker & Playblast Execution (`maya_worker.py`, `handlers/playblast.py`)

- **Stdlib-only & Py2/Py3 safe (`maya_worker.py:15-29`):** Uses only stdlib (`urllib`, `json`, `threading`, `time`, `os`, `sys`) with lazy `maya.cmds`/`maya.utils` imports (`:34-40`) so it runs inside any Maya Python environment without installing dependencies.
- **Interactive artist safety (`maya_worker.py:275-304`):** `userSetup.py` calls `maya_worker.start_if_spawned(ctx=pcore)`, which checks `UNIFIED_SPAWNED_BY_SERVER=1` or `UNIFIED_TASK_JOB_ID` before starting. Paired with `UNIFIED_SPAWNED_WORKERS_ONLY=1` on `POST /workers/register` (`job_routes.py:436-440`, HTTP `403` for non-spawned workers), this keeps artist sessions from picking up batch work.
- **Main-thread execution & heartbeats (`maya_worker.py:163-266`):** A daemon polling thread registers (`POST /workers/register`, advertising `metadata.handlers` to `task_catalog`), polls `POST /tasks/claim` every 5s, starts a companion 60s heartbeat daemon thread, and runs the handler on Maya's main thread via `maya.utils.executeInMainThreadWithResult(fn, payload, self.ctx)` (`:248-253`). Network errors (`URLError`/`OSError`) reset `registered = False` so the worker reconnects automatically after server restarts.
- **Playblast handler (`handlers/playblast.py:46-171`):**
  1. Unless `force=True`, `already_done()` checks whether `expected_output_dir` already has a media file whose `versioninfo.yml` `Source scene:` matches `scenefile` (returning `skipped: True` idempotently).
  2. Opens `scenefile` with prompts suppressed, calls optional `force_viewport_for_playblast()`, suppresses Prism autosave (`pcore.autoSaveDone(action=3)`), runs checked Prism `Playblast` states (or creates one with `useVersion='next'`), extracts the output path from `executed[0].ui.l_pathLast.text()`, and checks `<scenefile>.qclog` for `"Error"`.

---

### 4.4 AI-Driven QC Subsystem (`qc_engine.py`, `qc_ai_generator.py`, `qc_routes.py`, `handlers/qc_validate.py`)

```text
[AI Chat / REST / MCP]
   │  POST /qc/ai/chat  or  POST /qc/plugins/propose
   ▼
1. Name regex + Static AST Guard (validate_qc_source, qc_engine.py:79-118)
   │  Blocks 13 imports, 4 builtins, write-mode open(), 9 destructive calls
   ▼
2. Atomic write plugins/qc/<name>.py + Upsert into isolated "qc_staging" realm
   │  isolate={"store":"qc_staging","qc_engine":"qc_staging"}
   │  intercept=["read_only_store","noop_spawner","noop_notifier"]
   ▼
3. Dry-Run (POST /qc/plugins/{name}/dry_run, qc_engine.py:463-607)
   │  • target="server": runs check_server() inside staging qc_engine
   │  • target="dcc": ast.parse + _DryRunMockCmds + handlers.qc_validate.execute_check_spec()
   │  Persists dry_run_passed + dry_run_sha256 in entry meta
   ▼
4. Human Approval Gate (POST /qc/plugins/{name}/approve, qc_engine.py:609-644)
   │  • Requires dry_run_passed == True (else 400)
   │  • Re-hashes disk file; mismatch raises StaleDryRunError (HTTP 409)
   │  • Deliberately omitted from MCP tools (human-in-the-loop)
   ▼
5. Production Promotion (stage="production", isolate={}, intercept=[])
   │  • Server rules run on POST /qc/run, POST /jobs (qc_validate), and
   │    automatically on POST /tasks/{id}/complete (matching triggers)
   │  • DCC rules bundle into type="qc_validate" tasks with SHA-256 digests;
   │    maya_worker -> handlers/qc_validate.py verifies SHA-256 (QC_HASH_MISMATCH)
   │    and runs check() under 23-symbol _SAFE_BUILTINS
   ▼
6. Unified QC Log (GET /jobs/{job_id}/qc_log, job_routes.py:378-399)
      Merges pre-run server QC + Maya DCC results and writes <job_id>_qc.log
```

**AI Generator (`plugins/providers/qc_ai_generator.py`):**
- Defaults to keyless local LiteLLM gateway `http://127.0.0.1:38471/litellm/v1` (with SSO login path `/__vts/login`, translating upstream `401`/`403` into structured `SSOAuthRequiredError` -> HTTP `401 {sso_required, auth_url}` for `/app/qc-studio.html`).
- Auto-discovers chat models via `GET {base_url}/models` (`_PREFERRED_MODELS`, `:28-35`), keeps the last 8 chat turns, supports iterative in-place refinement via `editing_rule` (injecting current file source, Fiber error, last dry-run, and latest Maya test job result at `qc_routes.py:248-277`), runs a 2-attempt AST/JSON self-repair loop (`:680-725`), and provides deterministic offline server/DCC templates when `force_offline=True` or no gateway/key is configured (`:137-442`).

---

### 4.5 API, WebSocket, MCP & Web UI Surfaces

- **Core REST (`feature.job_routes`, `job_routes.py:259-586`):** `/health`, `/task_types`, `/jobs` (`GET`/`POST`), `/jobs/{id}` (`GET`/`DELETE`), `/jobs/{id}/qc_log`, `/jobs/{id}/cancel`, `/jobs/{id}/retry_failed`, `/workers`, `/workers/register`, `/tasks/claim`, `/tasks/{id}/heartbeat`, `/tasks/{id}/complete`, `/clients`, `/get_clients`, `/dashboard`.
- **QC REST (`feature.qc_routes`, `qc_routes.py:43-330`):** `/qc/plugins` (`GET`), `/qc/plugins/{name}` (`GET`/`DELETE`), `/qc/plugins/propose`, `/qc/plugins/{name}/{dry_run,approve,disable,test_scene}`, `/qc/run`, `/qc/ai/{status,models,chat}`.
- **Plugin Admin & Legacy UI:** `/plugins` (`GET`), `/plugins/{entry_id}/toggle`, `/plugins/reload` (`plugin_admin.py:23-42`); `/ui` (`legacy_ui.py:28-34`).
- **WebSocket (`WS /ws`, `ws_dispatch.py:80-148`):** Sends `registration`, handles `ping`→`pong`, worker identity registration (`registered`), `task_result`→`result_ack`, and pushes `run_task` to idle connected WS clients via `dispatch_pending()`.
- **MCP (`/mcp`, `mcp_server.py:37-226`):** Mounts `FastMCP` with a dedicated single-Task lifespan runner (`feature.mcp_server.lifespan`, `:189-223`) so AnyIO cancel scopes stay valid across live `/plugins/feature.mcp_server/toggle` cycles. When `MCP_READ_ONLY=1`, `ReadOnlyStoreProxy` (`loader/interceptors.py:9-45`) blocks all 19 mutating `Store` methods with `PermissionError`.
- **Web Frontends:**
  - `/app` (`frontend/index.html` + `app.js`): Schema-driven job submission from `/task_types`, approved QC checklist for `qc_validate`, job board with Retry/Cancel/Delete, expandable task table + QC verification log copy viewer. Polls REST every 3s (does not currently open `/ws`).
  - `/app/qc-studio.html` (`frontend/qc-studio.html` + `qc-studio.js`): Dedicated AI QC chat with LiteLLM/SSO banner, iterative refinement (`editing_rule`), editable JSON sample input for Dry-Run, Test on Scene, Approve, and filterable Production/Staging rule library.

---

## 5. Why It Was Built This Way (Design Decisions & Tradeoffs)

| Design Choice | Why It Was Chosen | Tradeoff / Constraint |
|---|---|---|
| **One YAML file per job + `os.replace`** (`store.py:54-58`) | Zero DB installation on artist workstations, human-readable/editable by TAs, isolated corruption tolerance, crash-safe atomic writes. | Single-process lock (`Store._lock`) and deterministic `.tmp` suffix assume only one server process owns a `data_dir`. |
| **3-Tier `Context` / `Fiber` / `Reconciler` runtime** (`core/`, `loader/`) | Flat FastAPI apps cannot cleanly unmount routes, drain dependent background tasks, sandbox staging plugins in-process, or roll back bad hot-reloads. | Higher internal conceptual surface than plain FastAPI routers; requires plugins to respect `INJECT`, `PROVIDES`, and `ctx.on_dispose`. |
| **Stdlib-only `maya_worker.py` + `start_if_spawned()`** | Maya ships locked-down embedded Python across multiple studio versions (Py2/Py3). Zero pip dependencies eliminate deployment friction; `UNIFIED_SPAWNED_BY_SERVER` stops interactive artist sessions from stealing batch jobs. | Worker uses HTTP polling (`urllib`) rather than WebSockets; UI-thread calls must marshal through `executeInMainThreadWithResult`. |
| **5-layer QC safety pipeline (AST + `qc_staging` + interceptors + SHA-256 dry-run pin + human-only approval)** | AI-generated Python runs inside both the live server and Maya workers. Layering static checks, realm isolation, TOCTOU hash pinning, and human promotion reduces blast radius without requiring containers. | Pragmatic defense-in-depth rather than a hardened OS/VM sandbox (see Gotchas #4–#5 below). |
| **Dedicated single-Task MCP lifespan** (`mcp_server.py:189-223`) | FastMCP's Streamable HTTP lifespan uses AnyIO task groups that crash if entered in one asyncio Task and exited in another during dynamic plugin toggles. | Adds a small `ready`/`stop_evt` handshake wrapper around `mcp_app.lifespan`. |

---

## 6. Known Gotchas, Bugs & Repo Debt (Code-Verified)

These are real, verified issues found directly in the current working tree — useful as a prioritized fix backlog:

### High Priority (Correctness & Safety)
1. **WebSocket disconnect requeues *all* running tasks globally (`plugins/features/ws_dispatch.py:132`):** On WS drop during a task, `handle_ws` calls `self.store.requeue_dead(now, lambda _pid: False)`. Because `alive` returns `False` for every PID, **all running tasks across all healthy HTTP and WS workers** are immediately treated as dead and requeued/failed.
2. **WebSocket `dispatch_pending()` ordering mismatch can strand tasks (`plugins/features/ws_dispatch.py:36, 55-57`):** Iterates `store.list_jobs()` (**newest-first**) but calls `store.claim()` (**oldest-first**). With ≥2 pending tasks for the same app, `claim()` transitions the oldest task to `running`, `claimed["id"] != task_id` triggers `continue`, and the claimed task is never pushed and stays stranded until lease expiry. Failed `send_json` (`:69-76`) also drops the client without releasing the claimed task.
3. **`feature.reaper` hardcodes `maya.exe` liveness (`plugins/features/reaper.py:48`, `liveness.py:7`):** Passes `liveness_svc.pid_alive` (default `image_name="maya.exe"`) regardless of `app_name`, so non-Maya workers (`Unreal`, `Blender`, `Python`) fail liveness checks, get requeued, and trigger `spawn_maya` (`reaper.py:201`). Meanwhile, `LivenessService.worker_is_alive()` (`plugins/providers/liveness.py:32-40`) falls back to bare `psutil.pid_exists(pid)`, weakening PID-reuse protection for `/workers` and `ClientRegistry`.
4. **QC AST / sandbox gaps (`qc_engine.py:79-118`, `handlers/qc_validate.py:14-38`):**
   - `validate_qc_source()` only catches literal `ast.Constant` modes in `open()` and does not block `Path.write_text()`/`write_bytes()` or inspect `dcc_script` strings.
   - An out-of-band disk edit followed by `dry_run()` + `approve()` skips `validate_qc_source()` because `dry_run()` hashes the disk file without re-validating or reloading (`qc_engine.py:485`).
   - `_SAFE_BUILTINS` in `handlers/qc_validate.py:14-38` omits `hasattr` and `Exception`, causing `NameError` in the offline Maya history template (`qc_ai_generator.py:164` when `auto_fix=True`) and `plugins/qc/disable_pan_zoom_playblast.py:24` on `setAttr` failure.
5. **Broken/untracked QC rule files on disk (`plugins/qc/`):**
   - `plugins/qc/camera_no_2d_pan_zoom.py:1, 40` executes top-level `import maya.cmds as cmds` (crashes on server) and passes unsupported `explanation=` kwarg to `QCRule(...)`.
   - `plugins/qc/disable_pan_zoom_playblast.py:15` mutates camera attributes unconditionally without checking `payload.get('auto_fix')`.

### Medium Priority (Runtime & Integration Quirks)
6. **WS `task_result` and MCP job creation bypass REST hooks:** WS `task_result` (`ws_dispatch.py:99-113`) skips post-completion server QC rules and `_server_qc_results` merging (`job_routes.py:499-550`). MCP `submit_playblast`/`submit_job` (`mcp_server.py:64, 84`) skip `qc_validate` auto-wiring and immediate `ws_dispatch.dispatch_pending()`.
7. **Broken Retry/Cancel links in `/ui` (`templates/jobs.html:39-41`):** Uses `GET` `<a href>` links for `/retry_failed` and `/cancel` (which are `POST`-only → HTTP `405`) and fires `DELETE` without awaiting `fetch` before `location.reload()`.
8. **Missing runtime dependency `httpx` in `unified_server/pyproject.toml`:** `qc_ai_generator.py:11` imports `httpx` at runtime, but `unified_server/pyproject.toml:21-25` only lists `httpx` under `dev-dependencies`.
9. **HMR boundaries (`loader/hmr.py`):** External edits to `entries.yml` are classified (`"entries_config"`) but ignored by `detect_affected()` (`:129`); custom `qc_dir` outside `root_dir` is skipped by `classify()` (`:63-66`); root modules (`store.py`, `reaper.py`, `core/*`, `loader/*`) require a restart.
10. **Maya worker / handler minor issues:** `maya_worker.py:216-217` calls `cmds.quit(force=True)` from the background worker thread; `handlers/playblast.py:126-163` lacks `try/finally` around `cmds.file(prompt=old_prompt)`; `maya_check.py:112` claims a real pending task without releasing it.
11. **Repo housekeeping:** Root `pyproject.toml` still points to nonexistent `TaskService`/`prism_task_service`; `README.md` and `README_v2.md` are duplicated v1 docs; `.pyc` files under `__pycache__/` were committed in `a3cad6aa`; `tests/test_spawner.py::test_spawner_dry_run` fails unless `VSPROJECT` is set in the shell environment; `store.py`/`reaper.py` use naive local timestamps while `client_registry.py`/`ws_dispatch.py` use UTC.
