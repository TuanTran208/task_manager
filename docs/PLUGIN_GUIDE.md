# Studio Task Manager — Plugin Authoring Guide

Practical guide for adding new **Providers**, **Features**, **QC Rules**, and **DCC Task Handlers** to `unified_server/`.

> For internal runtime mechanics (`Context`, `Fiber`, `Reconciler`, `HMRController`), see [`docs/ARCHITECTURE.md`](./ARCHITECTURE.md).

---

## 1. Choose the Right Extension Point

| You want to… | Build a… | Where it lives | Runs inside |
|---|---|---|---|
| Expose a shared service (`ctx.<name>`) for other plugins | **Provider Plugin** | `unified_server/plugins/providers/<name>.py` | Server (Python 3.10+) |
| Add REST endpoints, background loops, or dynamic task schemas | **Feature Plugin** | `unified_server/plugins/features/<name>.py` | Server (Python 3.10+) |
| Validate files, jobs, or Maya scenes automatically | **QC Rule Plugin** | `unified_server/plugins/qc/<name>.py` | Server or Maya worker |
| Execute a new task type inside Maya (`fbx_export`, `alembic`, etc.) | **DCC Task Handler** | `unified_server/handlers/<name>.py` | Maya embedded Python (**stdlib only**) |

---

## 2. Core Plugin Contract (Tier 3)

Every server plugin module exports up to four module-level attributes and an `apply` function (`core/fiber.py:47-94`):

```python
NAME = "feature.my_plugin"          # Unique identifier
PROVIDES = ("my_service",)          # Service keys published via ctx.set(...) (optional)
INJECT = {
    "http_app": True,               # True  = required (fiber stays INACTIVE until available)
    "ws_dispatch": False,           # False = optional (ctx.ws_dispatch may be None)
}

def apply(ctx: Context, config: dict) -> None:  # may also be async def or generator
    ...
```

### Non-Negotiable Rules
1. **Declare every service you read in `INJECT`.** Accessing an undeclared `ctx.<service>` raises `UndeclaredServiceError` (`core/context.py:311-320`).
2. **Make every side effect reversible.** Teardown runs in strict **LIFO** order on disable, reload, or failure:
   - Routes: `ctx.on_dispose(ctx.http_app.include_router(router))` — never call `app.include_router(...)` directly.
   - Task catalog entries: `ctx.on_dispose(ctx.task_catalog.register(spec))`
   - QC rules: `ctx.on_dispose(ctx.qc_engine.register(rule))`
   - Background loops: `ctx.spawn_task(coro_fn, name="...")` — never call `asyncio.create_task(...)` directly.
   - Services published via `ctx.set("key", obj)` are automatically disposed on stop.
3. **Never call `fiber.start()/stop()/reload()` on your own fiber** inside `apply()` or an `on_dispose` callback (causes an inertial self-deadlock).

---

## 3. Recipe 1: Provider Plugin

Use when exposing a reusable capability to multiple features.

**File:** `unified_server/plugins/providers/webhook.py`
```python
"""Webhook provider — sends job alerts to Slack/Teams."""
from __future__ import annotations

from typing import Any, Dict
import httpx
from core.context import Context

NAME = "provider.webhook"
PROVIDES = ("webhook",)
INJECT: Dict[str, bool] = {}


class WebhookService:
    def __init__(self, url: str):
        self.url = url
        self._client = httpx.AsyncClient(timeout=10.0)

    async def send(self, text: str) -> None:
        if self.url:
            await self._client.post(self.url, json={"text": text})

    async def close(self) -> None:
        await self._client.aclose()


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    svc = WebhookService(url=str(config.get("url", "")))
    ctx.on_dispose(svc.close)       # async cleanup callbacks are awaited automatically
    ctx.set("webhook", svc)
```

**Register it** in `unified_server/config.py` inside `build_default_entries()`:
```python
EntryConfig(
    id="provider.webhook",
    url="plugins.providers.webhook",
    config={"url": os.environ.get("STUDIO_WEBHOOK_URL", "")},
    disabled=not bool(os.environ.get("STUDIO_WEBHOOK_URL")),
),
```

---

## 4. Recipe 2: Feature Plugin (Routes + Task Schema)

Use when adding endpoints, background workers, or custom task schemas to `/app`.

**File:** `unified_server/plugins/features/alembic_tools.py`
```python
"""Alembic export task schema and helper endpoint."""
from __future__ import annotations

from typing import Any, Dict
from fastapi import APIRouter
from core.context import Context

NAME = "feature.alembic_tools"
PROVIDES = ()
INJECT = {
    "http_app": True,
    "task_catalog": True,
    "store": True,
}

ALEMBIC_SPEC = {
    "type": "alembic_export",
    "label": "Alembic Export (Maya)",
    "app_name": "Maya",
    "description": "Export animated geometry cache (.abc) from a Maya scene.",
    "fields": [
        {"name": "scenefile", "label": "Scene File", "kind": "file", "required": True, "default": ""},
        {"name": "output_path", "label": "Output .abc Path", "kind": "file", "required": True, "default": ""},
        {"name": "frame_range", "label": "Frame Range", "kind": "text", "required": False, "default": "1001-1100"},
    ],
}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    # 1. Register dynamic form schema (picked up automatically by /task_types and /app)
    ctx.on_dispose(ctx.task_catalog.register(ALEMBIC_SPEC))

    # 2. Mount reversible REST routes
    router = APIRouter(prefix="/alembic", tags=["alembic"])

    @router.get("/recent")
    def recent_exports() -> list[dict]:
        return [j for j in ctx.store.list_jobs(limit=50) if j.get("kind") == "alembic_export"]

    ctx.on_dispose(ctx.http_app.include_router(router))
```

**Register it** in `unified_server/config.py` (`build_default_entries()`):
```python
EntryConfig(id="feature.alembic_tools", url="plugins.features.alembic_tools"),
```

Because `ctx.on_dispose(...)` wraps both registrations, `POST /plugins/feature.alembic_tools/toggle` with `{"disabled": true}` cleanly removes `/alembic/recent` and removes `alembic_export` from `/task_types` without restarting the server.

---

## 5. Recipe 3: QC Rule Plugins (`plugins/qc/`)

QC plugins must pass the static AST guard (`validate_qc_source` in `plugins/providers/qc_engine.py:79-118`):
- **Filename & `QCRule.name`** must match `^[a-z][a-z0-9_]{1,48}$` (use the bare rule name, without a `"qc."` prefix).
- **Blocked by AST guard:** `subprocess`, `ctypes`, `socket`, `http`, `urllib`, `shutil`, `importlib`, `multiprocessing`, `signal`, `pty`, `webbrowser`, `ftplib`, `smtplib`; builtins `eval`, `exec`, `__import__`, `compile`; write-mode `open(..., "w"/"a"/"x"/"+" )`; and destructive calls `.system()`, `.popen()`, `.remove()`, `.unlink()`, `.rmdir()`, `.rmtree()`, `.removedirs()`, `.replace()`, `.rename()`.
- **Never import `maya.cmds` at module top level** — the module is imported by the server (outside Maya). Put Maya code inside `dcc_script` as a string.

### 5A. Server-Side QC Rule (runs on server after matching trigger or `/qc/run`)

**File:** `unified_server/plugins/qc/scene_naming_qc.py`
```python
"""Verify scene filename follows sq###_sh### naming."""
from __future__ import annotations

import os
import re
from typing import Any, Dict
from core.context import Context
from plugins.providers.qc_engine import QCIssue, QCResult, QCRule

NAME = "qc.scene_naming_qc"
INJECT = {"qc_engine": True}
_PATTERN = re.compile(r"sq\d{3}_sh\d{3}", re.IGNORECASE)


def _check(payload: Dict[str, Any]) -> QCResult:
    scenefile = str(payload.get("scenefile") or "")
    fname = os.path.basename(scenefile)
    if not fname or not _PATTERN.search(fname):
        return QCResult(
            rule="scene_naming_qc",
            passed=False,
            issues=[QCIssue(
                code="INVALID_SCENE_NAME",
                severity="error",
                message=f"Scene '{fname}' does not match sq###_sh### convention.",
                target=scenefile,
            )],
        )
    return QCResult(rule="scene_naming_qc", passed=True)


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    ctx.on_dispose(
        ctx.qc_engine.register(
            QCRule(
                name="scene_naming_qc",
                target="server",
                app_name="Maya",
                triggers=["playblast", "manual"],
                description="Verify scene filename matches sq###_sh### naming.",
                check_server=_check,
            )
        )
    )
```

### 5B. DCC-Side QC Rule (runs inside Maya via `handlers/qc_validate.py`)

DCC scripts are SHA-256 verified before execution and run inside a restricted `_SAFE_BUILTINS` namespace (`handlers/qc_validate.py:14-38`):
- Available builtins: `abs, all, any, bool, dict, enumerate, filter, float, int, isinstance, len, list, map, max, min, range, round, set, sorted, str, sum, tuple, zip`.
- **Important:** `__import__`, `open`, `hasattr`, `getattr`, and `Exception` are **not** in `_SAFE_BUILTINS`. Write pure Python using `cmds.*` and avoid `except Exception:` (or wait until Phase 2 workstream A4 adds `Exception`/`hasattr`).
- Always respect `bool(payload.get("auto_fix"))` before mutating the Maya scene.

**File:** `unified_server/plugins/qc/no_unknown_nodes_qc.py`
```python
"""Flag unknown nodes in Maya scenes (optional auto_fix deletion)."""
from __future__ import annotations

from typing import Any, Dict
from core.context import Context
from plugins.providers.qc_engine import QCRule

NAME = "qc.no_unknown_nodes_qc"
INJECT = {"qc_engine": True}

DCC_SCRIPT = """
def check(cmds, ctx, payload):
    unknowns = cmds.ls(type="unknown") or []
    auto_fix = bool(payload.get("auto_fix"))
    fixed = 0
    issues = []
    for node in unknowns:
        if auto_fix:
            cmds.delete(node)
            fixed += 1
        else:
            issues.append({
                "code": "UNKNOWN_NODE",
                "severity": "error",
                "message": "Scene contains unknown node: " + str(node),
                "target": str(node),
                "auto_fixable": True,
            })
    return {"passed": len(issues) == 0, "issues": issues, "auto_fixed": fixed}
"""


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    ctx.on_dispose(
        ctx.qc_engine.register(
            QCRule(
                name="no_unknown_nodes_qc",
                target="dcc",
                app_name="Maya",
                triggers=["manual"],
                description="Detect (and optionally delete) unknown nodes in Maya scenes.",
                dcc_script=DCC_SCRIPT,
            )
        )
    )
```

### Activating a QC Rule
- **Interactive / studio iteration:** Submit via `/app/qc-studio.html` or `POST /qc/plugins/propose` → `POST /qc/plugins/{name}/dry_run` → `POST /qc/plugins/{name}/approve` (stored in local `entries.yml`).
- **Built-in for the whole team (via git):** Also add `EntryConfig(id="qc.<name>", url="plugins.qc.<name>")` to `build_default_entries()` in `unified_server/config.py:248-252` so teammates get it automatically after `git pull`.

---

## 6. Recipe 4: DCC Task Handler (`unified_server/handlers/`)

Handlers execute inside Maya's embedded Python on the **main thread** via `maya_worker.py`.

### Invariants
- **Zero external dependencies:** Use Python stdlib + lazy `import maya.cmds as cmds` inside `run()` only. Never import FastAPI, Pydantic, httpx, or server plugins.
- **Always restore Maya state** (e.g., `cmds.file(prompt=old_prompt)`) inside `try/finally`.
- **Keep idempotent** when possible (skip work if expected output already matches source).

**File:** `unified_server/handlers/alembic_export.py`
```python
"""Maya Alembic export handler — stdlib + lazy maya.cmds only."""
from __future__ import print_function

import os


def run(payload, ctx):
    """Execute inside Maya's main thread. ctx is PrismCore (pcore) or None."""
    import maya.cmds as cmds

    scenefile = str(payload["scenefile"]).strip().strip('"').strip("'").replace("\\", "/")
    output_path = str(payload["output_path"]).strip().strip('"').strip("'").replace("\\", "/")
    frame_range = str(payload.get("frame_range") or "1001-1100")

    old_prompt = cmds.file(q=True, prompt=True)
    try:
        cmds.file(prompt=False)
        cmds.file(scenefile, open=True, force=True)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        start, end = frame_range.split("-", 1)
        cmds.loadPlugin("AbcExport", quiet=True)
        cmds.AbcExport(j=f"-frameRange {start} {end} -file {output_path}")
        return {"output": output_path, "qc": True}
    finally:
        cmds.file(prompt=old_prompt)
```

**Wire it into `unified_server/maya_worker.py`** (next to `playblast` and `qc_validate` around lines 61–73):
```python
try:
    from handlers.alembic_export import run as _alembic_run
    HANDLERS["alembic_export"] = _alembic_run
except Exception as _e:
    print("[worker] Could not load handlers/alembic_export.py: %s" % _e)
```

> **Multi-DCC Note:** Currently `feature.reaper` checks liveness against `maya.exe` by default (`plugins/features/reaper.py:48`). Non-Maya workers (`Unreal`, `Blender`, `Python`) are planned for Phase 2 Workstream C1 in [`docs/NEXT_PHASE_PLAN.md`](./NEXT_PHASE_PLAN.md).

---

## 7. Testing & Verifying Your Plugin

Before opening a PR, verify all three layers:

1. **Unit & Lifecycle Test (`unified_server/tests/`):**
   Test that your plugin starts cleanly, handles missing optional deps, and leaves zero leaked routes/services after `reconciler.toggle_entry(entry_id, disabled=True)` (see `tests/test_server_plugins.py` and `tests/test_qc_workflow.py` for patterns).
   ```powershell
   cd E:\MyProject\task_manager\unified_server
   .\.venv\Scripts\python.exe -m pytest tests/ -v -k "not test_spawner_dry_run"
   ```
2. **Live Isolated End-to-End Check:**
   ```powershell
   cd E:\MyProject\task_manager
   .\unified_server\.venv\Scripts\python.exe .dsh\skills\verify-unified-server\scripts\smoke_verify.py e2e
   ```
3. **Checklist before commit:**
   - [ ] All services read from `ctx.<svc>` are declared in `INJECT`.
   - [ ] Every route, task catalog entry, QC rule, and background task is registered with `ctx.on_dispose(...)` or `ctx.spawn_task(...)`.
   - [ ] Any new `Store` mutating method is added to `_STORE_MUTATING_METHODS` in `loader/interceptors.py` so `MCP_READ_ONLY` remains airtight.
   - [ ] Any new `plugins/qc/` file passes `validate_qc_source()` and has no top-level `maya.cmds` import.
   - [ ] Any new `handlers/` file imports stdlib + lazy `maya.cmds` only.
