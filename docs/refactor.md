Here is how your `unified_server/` repository layout evolves when upgraded into the paper's three-tier plugin hierarchy, keeping your existing frontend, tests, and zero-dependency `maya_worker.py` intact[1][2]:

```
unified_server/
├── server.py                  # Thin bootstrap: loads root Context + declarative Loader
├── config.py                  # Settings + declarative entry tree (replaces flat flags)
├── models.py                  # Pydantic request schemas (unchanged)
│
├── core/                      # ★ Tier 1: Core Library (Context &amp; Fiber runtime)
│   ├── context.py             # First-class Context (ctx), @@store/@@isolate/@@intercept, __get__
│   ├── effect.py              # execute() iterator &amp; ctx.effect() with LIFO disposal
│   └── fiber.py               # Fiber 5-state machine, ctx.use(), inertia, notify()
│
├── loader/                    # ★ Tier 2: Component Loader &amp; HMR
│   ├── reconciler.py          # Incremental per-field reconciliation &amp; group loading
│   └── hmr.py                 # 3-phase HMR (classify → detect → transactional reload)
│
├── plugins/                   # ★ Tier 3: Domain Plugins (split out from server.py)
│   ├── providers/             # Core infrastructure providers (publish via ctx.set)
│   │   ├── store.py           # Wraps YAML persistence (jobs/, archive/, workers.yml)
│   │   ├── http_app.py        # FastAPI host + route registration via ctx.effect
│   │   ├── liveness.py        # PID alive checks (psutil)
│   │   ├── spawner.py         # VsRunner.bat Maya launcher
│   │   ├── notifier.py        # Windows 11 toast notifications
│   │   └── task_catalog.py    # Service Broker for dynamic TASK_TYPES registration
│   │
│   └── features/              # Feature plugins (consume via inject)
│       ├── reaper.py          # 5s background loop (injects store, liveness, spawner, notifier)
│       ├── job_routes.py      # /jobs, /workers, /tasks/* REST endpoints
│       ├── ws_dispatch.py     # /ws WebSocket push dispatch
│       ├── mcp_server.py      # Optional /mcp FastMCP AI endpoint (with ctx.intercept)
│       └── legacy_ui.py       # Legacy /ui Jinja2 board (can be disabled in config)
│
├── handlers/                  # DCC task handlers (auto-discovered/registered)
│   └── playblast.py           # Real Prism playblast handler (unchanged)
│
├── maya_worker.py             # Standalone Maya-side worker (zero dependencies, unchanged)
├── maya_check.py              # Diagnostic script (unchanged)
├── test_worker.py             # Fake polling worker (unchanged)
├── submit_job.py              # CLI job submitter (unchanged)
├── frontend/                  # Web dashboard (/app) (unchanged)
├── templates/                 # Legacy Jinja2 templates (unchanged)
├── tests/                     # Existing tests + new core/loader unit tests
└── pyproject.toml

```

---

### How Each File Works

#### **Bootstrap &amp; Configuration**

* **server.py**: Becomes a minimal entrypoint that creates the root `Context`, loads the declarative configuration from `config.py`, and hands it to the loader—instead of hardcoding routes and loops directly[1][2].
* **config.py**: Resolves settings (`defaults → config.json → env vars`)[3] and builds the declarative entry tree (`id`, `url`, `isolate`, `intercept`, `config`, `disabled`), turning toggles like `ENABLE_MCP` and `UNIFIED_NO_SPAWN` into entry `disabled` flags[3][4].

#### **Tier 1 —** **core/** **(Runtime Primitives)**

* **core/effect.py**: Implements `execute()` and `ctx.effect()`, driving setup callbacks or `yield` generators and prepending each returned inverse onto `ctx.dispose` so cleanup runs in LIFO order[5].
* **core/context.py**: Implements the `Context` class with its three internal slots (`@@store`, `@@isolate`, `@@intercept`), `ctx.get`/`ctx.set`, `ctx.isolate`/`ctx.intercept`, and Python's `__get__` descriptor protocol so `ctx.store` checks `fiber.committed` and blocks undeclared or inactive access[8].
* **core/fiber.py**: Implements `ctx.use()`, the `Fiber` 5-state inertial lifecycle (`INACTIVE`, `LOADING`, `ACTIVE`, `UNLOADING`, `FAILED`), `notify()`, and `asyncio.create_task` scheduling (`fiber.inertia`) so dependents drain before a provider unloads[12].

#### **Tier 2 —** **loader/** **(Orchestration &amp; Live Reload)**

* **loader/reconciler.py**: Watches the entry tree from `config.py` and applies incremental per-field updates (e.g., reloading only on material `config` changes, toggling `disabled` entries, or reassigning `isolate` realms for `test_worker.py` / `VSPROJECT` isolation)[2].
* **loader/hmr.py**: Runs the 3-phase hot module replacement loop—classifying changed files, detecting stale plugin entries, and transactionally reloading them by evicting and backing up Python modules so syntax errors roll back cleanly[19].

#### **Tier 3 —** **plugins/** **(Your Task Manager Domain)**

* **plugins/providers/**: Wraps your existing modules (`store.py`, `liveness.py`, `spawner.py`, `notify.py`)[2] so each publishes its capability via `ctx.set(...)`[22]. **http\_app.py** owns the FastAPI instance and lets feature plugins mount/unmount routes through `ctx.effect`, while **task\_catalog.py** acts as a Service Broker so handlers and Maya workers register `TASK_TYPES` dynamically[23][24].
* **plugins/features/**: Splits your endpoints and background work into independent plugins that declare `inject` dependencies (e.g., `reaper.py` injects `store`, `liveness`, `spawner`, and `notifier`[2]; `mcp_server.py` uses `ctx.intercept` to enforce read-only AI access[25][26]).

#### **Unchanged Worker &amp; UI Files**

* **maya\_worker.py** **,** **handlers/** **,** **frontend/** **,** **submit\_job.py**: Stay untouched on disk[2]. `maya_worker.py` keeps zero external dependencies inside Maya[27], optionally reporting its active `HANDLERS` over `/workers/register` to feed `plugins/providers/task_catalog.py`[24][26].

🛠️ Ready to write the **Tier 1** **core/** **files** (`effect.py`, `context.py`, `fiber.py`) and a quick `pytest` check for the `store` \+ `reaper` pilot?