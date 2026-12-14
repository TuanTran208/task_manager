# Studio Task Manager (`task_manager`)

A local-first, crash-resilient background task manager for DCC & game engine pipelines (**Maya, Prism, Unreal Engine, Blender, Python**).

Designed around two core principles:
1. **Artist-friendly normal tool first:** Artists interact through a native **PySide2/PySide6** panel directly inside Maya, Prism, or Unreal.
2. **Optional AI hook (MCP):** The backend can optionally mount a curated **FastMCP** server at `/mcp`, allowing AI assistants to inspect connected apps and submit/monitor jobs.

---

## 1. Repository Structure

```text
task_manager/
├── README.md
├── README_v2.md                           # Previous version (TaskService-centric)
│
├── unified_server/                        # ★ PRIMARY — production server + worker
│   ├── pyproject.toml                     # uv package, `uv run server.py`
│   ├── server.py                          # FastAPI + ConnectedClient + WebSocket push + all endpoints
│   ├── store.py                           # Atomic YAML persistence (jobs/, archive/, workers.yml)
│   ├── reaper.py                          # Crash recovery, lease expiry, auto-spawner, finalizer
│   ├── spawner.py                         # Launches Maya via VsRunner.bat
│   ├── liveness.py                        # Process liveness check (psutil + image name)
│   ├── notify.py                          # Windows 11 toast notifications & text reports
│   ├── config.py                          # Settings (VsRunner auto-detection, env overrides)
│   ├── models.py                          # Pydantic request schemas
│   ├── maya_worker.py                     # Maya-side worker (standalone, auto-connects)
│   ├── maya_check.py                      # Maya connection diagnostic script
│   ├── test_worker.py                     # Fake worker for testing without DCC
│   ├── submit_job.py                      # CLI job submitter for testing
│   ├── handlers/
│   │   └── playblast.py                   # Prism playblast handler (ported from TaskService)
│   ├── templates/
│   │   └── jobs.html                      # Jinja2 job board (/ui)
│   └── tests/
│       ├── test_config.py
│       ├── test_spawner.py
│       ├── test_reaper.py
│       └── test_store.py
│
├── TaskService/                           # Legacy — original server + DCC client (kept for reference)
│   ├── prism_task_service/                # FastAPI server (api.py, api_combined.py, store.py, etc.)
│   ├── client/
│   │   ├── task_client.py                 # Original DCC worker loop
│   │   ├── task_manager_dialog.py         # 3-tab PySide DCC UI (works with unified server too)
│   │   └── handlers/playblast.py          # Original playblast handler
│   └── tests/
│
├── server_side/                           # Standalone SQLite + WebSocket prototype
│   ├── server_v2.py                       # SQLite (WAL) + WebSocket push + /dashboard
│   └── server_demo.py                     # Original in-memory prototype
│
├── client_side/                           # Async WebSocket/HTTP client prototype
│   └── app_client.py                      # MayaClient, PythonClient base classes
│
└── maya_task_worker.py                    # Standalone Maya worker (alternative location)
```

> **★ Use `unified_server/` for production.** It combines WebSocket push + ConnectedClient registry from `server_v2` with YAML persistence + crash recovery + auto-spawn from `TaskService` — all in one package.
>
> `TaskService/`, `server_side/`, and `client_side/` are kept for reference.

---

## 2. Key Architecture

| Component | Location | Role |
| :--- | :--- | :--- |
| **Server** | `unified_server/server.py` | FastAPI on port 4100. YAML persistence, ConnectedClient registry, WebSocket push, HTTP polling endpoints, `/dashboard`, `/ui`, `/mcp`. |
| **Reaper** | `unified_server/reaper.py` | Background loop every 5s: requeues dead tasks, auto-spawns Maya via VsRunner.bat, detects stalls, finalizes completed jobs, sends Windows toasts. |
| **Worker** | `unified_server/maya_worker.py` | Runs inside Maya. Registers with server, polls `POST /tasks/claim`, executes handlers on Maya's main thread, heartbeats, reports results. |
| **Handlers** | `unified_server/handlers/` | Task-type-specific logic. `playblast.py` opens the scene, runs Prism's Playblast state, returns output path. |
| **Prism Plugin** | `D:\Studio_New\Prism\...\Coda\Scripts\` | `background_task_utils_v2.py` submits jobs. `task_jobs_dialog_v2.py` shows dark-themed job board. |

### Data Flow

```
Artist clicks Submit in Prism
  → background_task_utils_v2.submit_task()
  → POST /jobs  →  task stored as "pending" in YAML
  → Reaper: no Maya alive?  →  spawns Maya via VsRunner.bat
  → Maya starts  →  maya_worker.start() registers + polls
  → POST /tasks/claim  →  task "running"
  → handlers/playblast.run() on main thread  →  playblast executes
  → POST /tasks/{id}/complete  →  task "done"
  → Reaper: job done  →  toast notification + archive
```

---

## 3. Quick Start

### 3.1 Install & Run the Server

```powershell
cd unified_server
uv sync
uv run server.py
```

Server at `http://127.0.0.1:4100`  
Dashboard at `http://127.0.0.1:4100/dashboard`  
Swagger at `http://127.0.0.1:4100/docs`

### 3.2 Start a Fake Worker (for testing without Maya)

```powershell
python unified_server/test_worker.py
```

### 3.3 Submit a Test Job

```powershell
python unified_server/submit_job.py              # single shot
python unified_server/submit_job.py --batch 5    # 5 shots
python unified_server/submit_job.py --list       # show recent jobs
```

### 3.4 Start the Worker in Maya

```python
exec(open(r"E:\MyProject\task_manager\unified_server\maya_worker.py").read())
```

Or for auto-start, add to your Prism/Maya `userSetup.py`:
```python
import sys, os
sys.path.insert(0, r"E:\MyProject\task_manager\unified_server")
import maya_worker
maya_worker.start(ctx=pcore)
```

### 3.5 Run Tests

```powershell
cd unified_server
uv run pytest tests/ -v
```

---

## 4. REST Endpoints

| Method & Path | Purpose |
| :--- | :--- |
| `GET /health` | Service status, version, online worker count, MCP status |
| `GET /workers` | Connected DCC apps with live PID checks |
| `GET /task_types` | Task catalog & form field schema |
| `GET /jobs?limit=50` | Persistent job history |
| `POST /jobs` | Submit a new job |
| `GET /jobs/{job_id}` | Full job & task details |
| `POST /jobs/{job_id}/retry_failed` | Reset failed tasks to pending |
| `POST /jobs/{job_id}/cancel` | Cancel pending tasks |
| `DELETE /jobs/{job_id}` | Permanently delete a job |
| `POST /workers/register` | Register a DCC worker (used by maya_worker.py) |
| `POST /tasks/claim` | Atomically claim a pending task |
| `POST /tasks/{task_id}/heartbeat` | Worker heartbeat for lease renewal |
| `POST /tasks/{task_id}/complete` | Report task result |
| `GET /clients` | ConnectedClient registry (live WebSocket + HTTP workers) |
| `WS /ws` | WebSocket endpoint for push dispatch |
| `GET /dashboard` | Live HTML dashboard (auto-refresh, dark theme) |
| `GET /ui` | Jinja2 job board |
| `GET /docs` | Interactive Swagger |
| `/mcp` | Optional FastMCP AI endpoint |

---

## 5. Configuration

`unified_server/config.py` loads defaults, then `%LOCALAPPDATA%\Prism\unified_task_service\config.json`, then env vars:

| Setting / Env Var | Default | Description |
| :--- | :--- | :--- |
| `UNIFIED_TASK_SERVICE_PORT` | `4100` | Server port |
| `PRISM_TASK_SERVICE_URL` | `http://127.0.0.1:4100` | URL used by workers |
| `ENABLE_MCP` | `1` | Set to `0` to disable `/mcp` |
| `UNIFIED_NO_SPAWN` | `0` | Set to `1` to disable auto-spawn (testing) |
| `VSRUNNER` / `VSTOOLS` | Auto-detected → `C:\vsRunner.bat` | Path to VsRunner.bat |
| `VSPROJECT` | (required) | Project name for Maya spawn |
| `VSMAYA` | (optional) | Maya version for spawn |
| `data_dir` | `%LOCALAPPDATA%\Prism\unified_task_service` | YAML storage |

---

## 6. Adding a New Task Type

1. **Create a handler** in `unified_server/handlers/`:
   ```python
   def run(payload, ctx):
       # ctx is the Prism core (pcore), payload has task parameters
       return {"output": output_path, "qc": True}
   ```

2. **Register it in `maya_worker.py`**:
   ```python
   import handlers.fbx_export
   HANDLERS["fbx_export"] = handlers.fbx_export.run
   ```

3. **Add its schema** to `TASK_TYPES` in `server.py`.

---

## 7. Prism Plugin Files

Located at `D:\Studio_New\Prism\Plugins\Custom\Coda\Scripts\`:

| File | Purpose |
| :--- | :--- |
| `background_task_utils_v2.py` | Job submission (POST /jobs), PlayblastConfigUI, VsRunner detection |
| `task_jobs_dialog_v2.py` | Dark-themed job board with Start Service, status colors |

Switch your Coda plugin import from `background_task_utils` to `background_task_utils_v2` and from `task_jobs_dialog` to `task_jobs_dialog_v2`.