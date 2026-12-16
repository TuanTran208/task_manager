# Unified Task Server — Production Guide

Local-first, crash-resilient background task manager for DCC pipelines.  
One server, one worker, one web dashboard — zero external dependencies for Maya.

---

## 1. What It Does

```
Artist clicks Submit Playblast in Prism
  → Job appears in web dashboard as "pending"
  → Reaper detects no Maya running → auto-launches Maya via VsRunner.bat
  → Maya starts, worker auto-registers, polls server for tasks
  → Worker claims task, runs playblast on main thread, reports result
  → Reaper finishes job, archives it, sends Windows toast notification
```

All state survives server restarts (atomic YAML writes). Dead workers are requeued automatically. Stalled tasks trigger notifications. The web dashboard updates every 3 seconds.

---

## 2. Repository Layout

```
unified_server/
├── server.py              # FastAPI server — all REST + WebSocket endpoints
├── store.py               # YAML persistence (jobs/, archive/, workers.yml)
├── reaper.py              # Background loop: crash recovery, auto-spawn, stall detection, finalizer
├── spawner.py             # VsRunner.bat Maya launcher
├── liveness.py            # PID alive checks (psutil)
├── notify.py              # Windows 11 toast notifications
├── config.py              # Settings — env vars, config.json, VsRunner auto-detection
├── models.py              # Pydantic request schemas
│
├── maya_worker.py         # ★ Maya-side worker — standalone, runs inside Maya
├── maya_check.py          # Maya connection diagnostic script
├── test_worker.py         # Fake polling worker for testing without DCC
├── submit_job.py          # CLI job submitter for testing
│
├── handlers/
│   └── playblast.py       # Real Prism playblast handler (ported from TaskService)
│
├── frontend/
│   ├── index.html         # Web dashboard (served at /app)
│   ├── app.js             # Dashboard logic (auto-refresh, job board, detail panel)
│   └── styles.css         # Dark theme
│
├── templates/
│   └── jobs.html          # Legacy Jinja2 job board (/ui)
│
├── tests/
│   ├── test_config.py     # Settings resolution
│   ├── test_spawner.py    # Spawner diagnostics
│   ├── test_reaper.py     # Reaper logic (mocked)
│   └── test_store.py      # YAML persistence
│
└── pyproject.toml         # uv package — `uv sync && uv run server.py`
```

---

## 3. Quick Start

### 3.1 Install

```powershell
cd E:\MyProject\task_manager\unified_server
uv sync
```

### 3.2 Start the Server

```powershell
uv run server.py
```

- Server: `http://127.0.0.1:4100`
- Web Dashboard: `http://127.0.0.1:4100/app`
- Swagger Docs: `http://127.0.0.1:4100/docs`
- Legacy UI: `http://127.0.0.1:4100/ui`
- Dashboard: `http://127.0.0.1:4100/dashboard`

### 3.3 Test Without Maya

**Terminal 1 — Server:**
```powershell
$env:UNIFIED_NO_SPAWN = "1"   # skip auto-spawn during testing
uv run server.py
```

**Terminal 2 — Fake worker:**
```powershell
python test_worker.py
```

**Terminal 3 — Submit jobs:**
```powershell
python submit_job.py                    # single shot
python submit_job.py --batch 5          # 5 shots
python submit_job.py --list             # show recent jobs
python submit_job.py --watch <job_id>   # watch live
```

Open `http://127.0.0.1:4100/app` to watch the dashboard update in real time.

### 3.4 Run Tests

```powershell
uv run pytest tests/ -v
```

---

## 4. Using in Maya (Production)

### 4.1 Start the Worker

In Maya's Script Editor (Python tab):

```python
exec(open(r"E:\MyProject\task_manager\unified_server\maya_worker.py").read())
```

Expected output:
```
==================================================
Unified Server Maya Worker
  URL:      http://127.0.0.1:4100
  PID:      12345
  Handlers: ['playblast', 'fbx_export', 'python_script']
==================================================
[worker] Loaded real playblast handler from handlers/playblast.py
[worker] Prism core detected: PrismCore
[worker] Registered PID=12345 -> http://127.0.0.1:4100
```

### 4.2 Auto-Start (userSetup.py)

Add to your Prism/Maya `userSetup.py` so every Maya instance auto-connects:

```python
import sys, os

# Add unified_server to path
sys.path.insert(0, r"E:\MyProject\task_manager\unified_server")

import maya_worker
maya_worker.start_if_spawned(ctx=pcore)  # pcore = Prism core object
```

### 4.3 Diagnose Connection Issues

```python
exec(open(r"E:\MyProject\task_manager\unified_server\maya_check.py").read())
```

Shows step-by-step: server health, worker registration, pending jobs, task claim.

---

## 5. REST API Reference

All endpoints at `http://127.0.0.1:4100`.

### Health & Info

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Service status, version, online worker count, MCP status |
| `GET` | `/task_types` | Task catalog with field schemas |
| `GET` | `/workers` | Registered DCC workers with live PID aliveness checks |
| `GET` | `/clients` | ConnectedClient registry (WebSocket + HTTP) |

### Jobs

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/jobs?limit=50` | Job history (newest first) |
| `POST` | `/jobs` | Submit a new job |
| `GET` | `/jobs/{job_id}` | Full job with per-task details |
| `POST` | `/jobs/{job_id}/retry_failed` | Reset failed tasks to pending |
| `POST` | `/jobs/{job_id}/cancel` | Cancel pending tasks |
| `DELETE` | `/jobs/{job_id}` | Delete permanently |

### Worker Protocol (used by maya_worker.py)

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/workers/register` | Register DCC instance `{pid, app_name, metadata}` |
| `POST` | `/tasks/claim` | Atomically claim pending task `{pid, app_name}` → `204` if none |
| `POST` | `/tasks/{id}/heartbeat` | Renew lease `{pid}` |
| `POST` | `/tasks/{id}/complete` | Report result `{ok, result, error}` |

### WebSocket & UI

| Method | Path | Description |
|--------|------|-------------|
| `WS` | `/ws` | WebSocket push dispatch for real-time clients |
| `GET` | `/app` | Web dashboard (dark theme, auto-refresh) |
| `GET` | `/dashboard` | Legacy inline dashboard |
| `GET` | `/ui` | Jinja2 job board |
| `GET` | `/docs` | Interactive Swagger |
| `/mcp` | (optional) | FastMCP AI endpoint |

---

## 6. Job Submission Format

```json
POST /jobs
{
    "kind": "playblast",
    "title": "Playblast: shot_C00.05...ma",
    "project": "ARK",
    "user": "artist.name",
    "config": {},
    "tasks": [
        {
            "type": "playblast",
            "app_name": "Maya",
            "max_attempts": 2,
            "payload": {
                "seq": "C00.05.ToUchronia.Act1",
                "shot": "Shot0010",
                "scenefile": "//server/project/.../shot_..._v0004.ma",
                "config": {},
                "expected_output_dir": "//server/project/.../playblast/v0003"
            }
        }
    ]
}
```

Response:
```json
{"job_id": "20261208_153000_a1b2c3"}
```

---

## 7. Adding a New Task Type

### 7.1 Create a handler

New file: `unified_server/handlers/fbx_export.py`

```python
def run(payload, ctx):
    """ctx is the Prism core (pcore), payload has task parameters."""
    import maya.cmds as cmds
    scenefile = payload["scenefile"]
    output_path = payload.get("output_path", "")
    # ... your export logic ...
    return {"output": output_path, "qc": True}
```

### 7.2 Register in maya_worker.py

```python
import handlers.fbx_export
HANDLERS["fbx_export"] = handlers.fbx_export.run
```

### 7.3 Add schema to server.py

Add to the `TASK_TYPES` list in `server.py` so the web dashboard's submit form picks it up:

```python
{
    "type": "fbx_export",
    "label": "FBX Export (Maya)",
    "app_name": "Maya",
    "description": "Export animation or rig FBX from a Maya scene.",
    "fields": [
        {"name": "scenefile", "label": "Scene File", "kind": "file", "required": True, "default": ""},
        {"name": "output_path", "label": "Output FBX Path", "kind": "file", "required": False, "default": ""},
    ],
},
```

---

## 8. Configuration

`config.py` resolves settings in this order: **defaults → `config.json` → environment variables**.

### Environment Variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `UNIFIED_TASK_SERVICE_PORT` | `4100` | Server port |
| `PRISM_TASK_SERVICE_URL` | `http://127.0.0.1:4100` | Worker connection URL |
| `VSRUNNER` / `VSTOOLS` | Auto-detect → `C:\vsRunner.bat` | Path to VsRunner.bat |
| `VSPROJECT` | *(required)* | Project name for Maya auto-spawn |
| `VSMAYA` | *(optional)* | Maya version for auto-spawn (e.g. `maya2024`) |
| `ENABLE_MCP` | `1` | Set to `0` to disable AI `/mcp` endpoint |
| `UNIFIED_NO_SPAWN` | `0` | Set to `1` to disable Maya auto-spawn (testing) |

### Data Directory

Jobs, workers, reports, and logs are stored at:  
`%LOCALAPPDATA%\Prism\unified_task_service\`

```
Prism/unified_task_service/
├── jobs/               # Active job YAML files (one per job)
│   └── archive/        # Completed/cancelled jobs
├── workers.yml         # Registered DCC worker registry
├── reports/            # Text reports per job
├── service.log         # Server logs
└── config.json         # Optional persistent settings overrides
```

---

## 9. Reaper Loop (Every 5 Seconds)

The Reaper background task runs continuously and handles:

| Step | What it does |
|------|-------------|
| **Requeue dead** | Checks all `running` tasks — if worker PID is dead or lease expired, resets to `pending` (or `failed` at max attempts) |
| **Clear stale spawns** | Removes spawn entries that timed out without a worker registering |
| **Spawn gate** | If a job has `pending` Maya tasks and no Maya worker is alive → launches Maya via `VsRunner.bat` |
| **Stall detection** | Notifies if a task runs too long with no progress, or if an idle worker ignores pending work |
| **Finish & archive** | Marks completed jobs terminal, writes report, sends toast, moves to `archive/` |

Set `UNIFIED_NO_SPAWN=1` to skip the spawn gate during testing.

---

## 10. Prism Plugin Files

Located at `D:\Studio_New\Prism\Plugins\Custom\Coda\Scripts\`:

| File | Purpose |
|------|---------|
| `background_task_utils_v2.py` | Job submission (`submit_task`), `PlayblastConfigUI`, playblast utilities |
| `task_jobs_dialog_v2.py` | Dark-themed job board dialog inside Maya/Prism with Start Service button |

Switch your Coda plugin imports from the original `background_task_utils` → `background_task_utils_v2` and `task_jobs_dialog` → `task_jobs_dialog_v2`.

---

## 11. CLI Reference

```powershell
# Submit test jobs
python submit_job.py                     # single playblast shot
python submit_job.py --batch 5           # 5 fake shots
python submit_job.py --type fbx_export   # different task type
python submit_job.py --app Unreal        # target Unreal Engine

# Inspect
python submit_job.py --list              # last 10 jobs
python submit_job.py --limit 50          # last 50
python submit_job.py --status <job_id>   # full detail
python submit_job.py --watch <job_id>    # live progress

# Manage
python submit_job.py --retry <job_id>    # retry failed tasks
python submit_job.py --cancel <job_id>   # cancel job
python submit_job.py --delete <job_id>   # delete permanently
```