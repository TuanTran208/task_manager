"""Unified Studio Task Server — WebSocket push + ConnectedClient registry + crash recovery.

Combines the best of both worlds:
- ConnectedClient registry + WebSocket push dispatch (from server_v2)
- YAML persistence + Reaper + auto-spawn + notifications (from TaskService)
- Compatible with both task_client.py (HTTP polling) and app_client.py (WebSocket)
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import sys
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from config import Settings
from models import ClaimIn, CompleteIn, HeartbeatIn, JobIn, WorkerRegisterIn
from reaper import Reaper
from store import Store

import liveness
import notify

logger = logging.getLogger("unified_server")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
ENABLE_MCP = os.environ.get("ENABLE_MCP", "1") == "1"
NO_SPAWN = os.environ.get("UNIFIED_NO_SPAWN", "0") == "1"
_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
if not _TEMPLATES_DIR.exists():
    _TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
_TEMPLATES = Jinja2Templates(directory=str(_TEMPLATES_DIR))

_APP_IMAGES = {
    "maya": "maya.exe",
    "unreal": "UnrealEditor.exe",
    "blender": "blender.exe",
    "python": "python.exe",
}

# Task catalog — add new task types here
TASK_TYPES: List[Dict[str, Any]] = [
    {
        "type": "playblast",
        "label": "Playblast (Maya / Prism)",
        "app_name": "Maya",
        "description": "Open scene in Maya and run Prism Playblast state.",
        "fields": [
            {"name": "scenefile", "label": "Scene File", "kind": "file", "required": True, "default": ""},
            {"name": "seq", "label": "Sequence", "kind": "text", "required": False, "default": ""},
            {"name": "shot", "label": "Shot", "kind": "text", "required": False, "default": ""},
            {"name": "expected_output_dir", "label": "Output Dir (optional)", "kind": "dir", "required": False, "default": ""},
        ],
    },
    {
        "type": "fbx_export",
        "label": "FBX Export (Maya)",
        "app_name": "Maya",
        "description": "Export animation or rig FBX from a Maya scene.",
        "fields": [
            {"name": "scenefile", "label": "Scene File", "kind": "file", "required": True, "default": ""},
            {"name": "output_path", "label": "Output FBX Path", "kind": "file", "required": False, "default": ""},
            {"name": "seq", "label": "Sequence", "kind": "text", "required": False, "default": ""},
            {"name": "shot", "label": "Shot", "kind": "text", "required": False, "default": ""},
            {"name": "bake_anim", "label": "Bake Animation", "kind": "bool", "required": False, "default": True},
        ],
    },
    {
        "type": "qc_validate",
        "label": "QC Validate Scene (Maya)",
        "app_name": "Maya",
        "description": "Run studio QC validators on a scene file.",
        "fields": [
            {"name": "scenefile", "label": "Scene File", "kind": "file", "required": True, "default": ""},
            {"name": "seq", "label": "Sequence", "kind": "text", "required": False, "default": ""},
            {"name": "shot", "label": "Shot", "kind": "text", "required": False, "default": ""},
            {"name": "auto_fix", "label": "Auto-Fix Issues", "kind": "bool", "required": False, "default": False},
        ],
    },
    {
        "type": "unreal_import",
        "label": "Unreal Import / Sequencer Sync",
        "app_name": "Unreal",
        "description": "Import FBX/camera into Unreal Engine and update Level Sequence.",
        "fields": [
            {"name": "asset_path", "label": "Source FBX / Asset", "kind": "file", "required": True, "default": ""},
            {"name": "target_content_path", "label": "UE Content Path", "kind": "text", "required": True, "default": "/Game/Cinematics/"},
            {"name": "seq", "label": "Sequence", "kind": "text", "required": False, "default": ""},
            {"name": "shot", "label": "Shot", "kind": "text", "required": False, "default": ""},
        ],
    },
    {
        "type": "python_script",
        "label": "Run Python Script",
        "app_name": "Python",
        "description": "Execute a custom Python pipeline script.",
        "fields": [
            {"name": "script_path", "label": "Script Path (.py)", "kind": "file", "required": True, "default": ""},
            {"name": "args_json", "label": "Args (JSON)", "kind": "text", "required": False, "default": "{}"},
        ],
    },
]


# ---------------------------------------------------------------------------
# ConnectedClient — the live DCC/engine connection registry
# ---------------------------------------------------------------------------
@dataclass
class ConnectedClient:
    client_id: str
    websocket: Optional[WebSocket]            # None for HTTP-only clients
    app_name: str = "unknown"
    pid: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)
    status: str = "idle"                      # "idle" | "busy"
    current_task_id: Optional[str] = None
    connected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_seen: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    tasks_completed: int = 0                  # for worker recycling
    launched_by_job: Optional[str] = None     # which job spawned this worker

    def to_dict(self) -> Dict[str, Any]:
        return {
            "client_id": self.client_id,
            "app_name": self.app_name,
            "pid": self.pid,
            "metadata": self.metadata,
            "status": self.status,
            "current_task_id": self.current_task_id,
            "connected_at": self.connected_at,
            "last_seen": self.last_seen,
            "tasks_completed": self.tasks_completed,
            "launched_by_job": self.launched_by_job,
        }


# ---------------------------------------------------------------------------
# ConnectedClient Registry
# ---------------------------------------------------------------------------
class ClientRegistry:
    """Thread-safe ConnectedClient registry shared by REST and WebSocket handlers."""

    def __init__(self):
        self._clients: Dict[str, ConnectedClient] = {}
        self._lock = asyncio.Lock()

    async def add(self, client: ConnectedClient) -> None:
        async with self._lock:
            self._clients[client.client_id] = client

    async def remove(self, client_id: str) -> Optional[ConnectedClient]:
        async with self._lock:
            return self._clients.pop(client_id, None)

    async def get(self, client_id: str) -> Optional[ConnectedClient]:
        async with self._lock:
            return self._clients.get(client_id)

    async def all(self, app_name: Optional[str] = None) -> List[ConnectedClient]:
        async with self._lock:
            items = list(self._clients.values())
        if app_name:
            items = [c for c in items if c.app_name.lower() == app_name.lower()]
        return items

    async def idle_by_app(self, app_name: str) -> List[ConnectedClient]:
        """Return idle WebSocket-capable clients for push dispatch."""
        async with self._lock:
            return [
                c for c in self._clients.values()
                if c.app_name.lower() == app_name.lower()
                and c.status == "idle"
                and c.websocket is not None
            ]

    async def touch(self, pid: int) -> None:
        now = datetime.now(timezone.utc).isoformat()
        async with self._lock:
            for c in self._clients.values():
                if c.pid == pid:
                    c.last_seen = now
                    break

    async def set_busy(self, client_id: str, task_id: str) -> None:
        async with self._lock:
            c = self._clients.get(client_id)
            if c:
                c.status = "busy"
                c.current_task_id = task_id

    async def set_idle(self, client_id: str) -> None:
        async with self._lock:
            c = self._clients.get(client_id)
            if c:
                c.status = "idle"
                c.current_task_id = None
                c.tasks_completed += 1


# ---------------------------------------------------------------------------
# Helper: worker status enrichment
# ---------------------------------------------------------------------------
def _worker_is_alive(pid: int, app_name: str) -> bool:
    """Check if a worker process is alive.

    First tries the image-name-specific check (maya.exe, UnrealEditor.exe, etc.).
    Falls back to plain pid_exists so test workers (python.exe) also show as alive.
    """
    image = _APP_IMAGES.get(str(app_name or "").lower())
    if image:
        if liveness.pid_alive(pid, image_name=image):
            return True
        # Name didn't match (e.g. test worker running as python.exe).
        # Fall through to generic pid check.
    try:
        import psutil
        return psutil.pid_exists(pid)
    except Exception:
        return False


def _collect_workers(store: Store, registry: ClientRegistry, app_name: Optional[str] = None) -> list:
    """Enrich registered workers with live PID state and active task info."""
    from datetime import datetime as dt

    all_workers = store.list_all_workers()
    workers_map: Dict[int, dict] = {}
    for w in all_workers:
        pid = w.get("pid")
        if pid is not None:
            workers_map[int(pid)] = w

    # Find running tasks by PID
    running_by_pid: Dict[int, Dict[str, Any]] = {}
    for job in store.list_jobs(limit=200, include_archive=False):
        for t in job.get("tasks") or []:
            if t.get("status") == "running" and t.get("worker_pid") is not None:
                payload = t.get("payload") or {}
                shot = "-".join(p for p in (payload.get("seq"), payload.get("shot")) if p)
                running_by_pid[int(t["worker_pid"])] = {
                    "job_id": job.get("id"),
                    "job_title": job.get("title"),
                    "task_id": t.get("id"),
                    "task_type": t.get("type"),
                    "shot": shot,
                }

    results: List[Dict[str, Any]] = []
    for pid_key, info in workers_map.items():
        try:
            pid = int(pid_key)
        except (TypeError, ValueError):
            continue
        w_app = str(info.get("app_name") or "")
        if app_name and w_app.lower() != app_name.lower():
            continue
        alive = _worker_is_alive(pid, w_app)
        current = running_by_pid.get(pid)
        if not alive:
            status = "offline"
        elif current is not None:
            status = "busy"
        else:
            status = "idle"
        results.append({
            "pid": pid,
            "app_name": w_app,
            "alive": alive,
            "status": status,
            "current_task": current,
            "metadata": info.get("metadata") or {},
            "registered": info.get("registered"),
            "last_seen": info.get("last_seen"),
            "launched_by_job": info.get("launched_by_job"),
        })

    order = {"busy": 0, "idle": 1, "offline": 2}
    results.sort(key=lambda w: (order.get(w["status"], 9), w["app_name"], w["pid"]))
    return results


# ---------------------------------------------------------------------------
# MCP (AI assistant) mount — optional
# ---------------------------------------------------------------------------
def _build_mcp(store: Store, registry: ClientRegistry):
    """Build optional FastMCP app sharing the exact same Store and ClientRegistry."""
    from fastmcp import FastMCP

    mcp = FastMCP("Unified Task Server")

    @mcp.tool
    def list_connected_workers(app_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """List connected DCC/engine apps and whether they are idle, busy, or offline."""
        return _collect_workers(store, registry, app_name=app_name)

    @mcp.tool
    def list_task_types() -> List[Dict[str, Any]]:
        """List supported background task types and their required payload fields."""
        return TASK_TYPES

    @mcp.tool
    def submit_playblast(
        scene_path: str,
        seq: str = "",
        shot: str = "",
        project: str = "",
        user: str = "",
        title: str = "",
        expected_output_dir: str = "",
    ) -> Dict[str, Any]:
        """Submit a Maya playblast job. Reaper will auto-launch Maya if no worker is running."""
        job_title = title or f"Playblast: {Path(scene_path).name}"
        payload: Dict[str, Any] = {"scenefile": scene_path, "seq": seq, "shot": shot}
        if expected_output_dir:
            payload["expected_output_dir"] = expected_output_dir
        job_id = store.create_job(
            kind="playblast",
            title=job_title,
            project=project or os.environ.get("VSPROJECT", "default"),
            user=user or os.environ.get("USERNAME", "artist"),
            config={"source": "mcp"},
            tasks=[{"type": "playblast", "app_name": "Maya", "payload": payload, "max_attempts": 2}],
        )
        return {"job_id": job_id, "job": store.get_job(job_id)}

    @mcp.tool
    def submit_job(
        kind: str,
        title: str,
        tasks: List[Dict[str, Any]],
        project: str = "",
        user: str = "",
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Submit a generic multi-task job."""
        job_id = store.create_job(
            kind=kind, title=title,
            project=project or os.environ.get("VSPROJECT", "default"),
            user=user or os.environ.get("USERNAME", "artist"),
            config=config or {"source": "mcp"},
            tasks=tasks,
        )
        return {"job_id": job_id, "job": store.get_job(job_id)}

    @mcp.tool
    def list_recent_jobs(limit: int = 20) -> List[Dict[str, Any]]:
        """List recent jobs and their statuses from persistent YAML history."""
        return store.list_jobs(limit=limit)

    @mcp.tool
    def get_job_status(job_id: str) -> Dict[str, Any]:
        """Get full status, per-task attempts, errors, and output paths for a job."""
        job = store.get_job(job_id)
        if job is None:
            return {"error": f"job not found: {job_id}"}
        return job

    @mcp.tool
    def retry_failed_job(job_id: str) -> Dict[str, Any]:
        """Reset failed tasks in a job back to pending."""
        return {"job_id": job_id, "reset": store.retry_failed(job_id)}

    @mcp.tool
    def cancel_job(job_id: str) -> Dict[str, Any]:
        """Cancel pending tasks in a job."""
        store.cancel_job(job_id)
        return {"job_id": job_id, "ok": True}

    @mcp.tool
    def list_clients(app_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """List live ConnectedClient entries (WebSocket + HTTP workers)."""
        import asyncio as _asyncio

        async def _get():
            clients = await registry.all(app_name=app_name)
            return [c.to_dict() for c in clients]

        loop = _asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures
            future = concurrent.futures.Future()

            async def _run():
                try:
                    future.set_result(await _get())
                except Exception as e:
                    future.set_exception(e)

            loop.create_task(_run())
            return future.result(timeout=5)
        return loop.run_until_complete(_get())

    return mcp.http_app(path="/")


# ---------------------------------------------------------------------------
# Push dispatch: send pending tasks to idle WebSocket clients
# ---------------------------------------------------------------------------
async def dispatch_pending(store: Store, registry: ClientRegistry) -> int:
    """Push pending tasks over WebSocket to idle connected clients."""
    dispatched = 0
    # Collect pending tasks
    pending_tasks: list[tuple] = []  # (job, task)
    for job in store.list_jobs(limit=500, include_archive=False):
        if job.get("status") in ("done", "failed", "cancelled"):
            continue
        for t in job.get("tasks") or []:
            if t["status"] == "pending":
                pending_tasks.append((job, t))

    if not pending_tasks:
        return 0

    for job, task in pending_tasks:
        app_name = task.get("app_name", "")
        idle_clients = await registry.idle_by_app(app_name)
        if not idle_clients:
            continue

        client = idle_clients[0]  # first available
        task_id = task["id"]

        # Atomically claim with the real worker PID (so reaper can check liveness)
        claimed = store.claim(app_name, client.pid, 15)  # 15-min lease
        if claimed is None or claimed["id"] != task_id:
            continue

        await registry.set_busy(client.client_id, task_id)
        try:
            await client.websocket.send_json({"type": "run_task", "task": task})
            dispatched += 1
            logger.info("Pushed task %s to client %s (%s)", task_id, client.client_id, client.app_name)
        except Exception as exc:
            logger.warning("Push failed for task %s to client %s: %s", task_id, client.client_id, exc)
            await registry.remove(client.client_id)
            # Requeue via reaper on next tick

    return dispatched


# ---------------------------------------------------------------------------
# WebSocket handler
# ---------------------------------------------------------------------------
async def handle_ws(websocket: WebSocket, registry: ClientRegistry, store: Store, settings: Settings) -> None:
    await websocket.accept()
    client_id = str(uuid.uuid4())
    client = ConnectedClient(client_id=client_id, websocket=websocket)
    await registry.add(client)
    await websocket.send_json({"type": "registration", "client_id": client_id})

    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            msg_type = data.get("type")

            async def _update_last_seen():
                c = await registry.get(client_id)
                if c:
                    c.last_seen = datetime.now(timezone.utc).isoformat()

            await _update_last_seen()

            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
            elif msg_type == "task_result":
                task_id = data["task_id"]
                ok = data.get("status", "done") in ("done", "completed", "success")
                result = data.get("result") or {}
                error = data.get("error")
                store.complete(task_id, ok, result, error)
                await registry.set_idle(client_id)
                store.touch_worker(client.pid)
                job_id = task_id.rsplit("-", 1)[0]
                job = store.get_job(job_id)
                await websocket.send_json({"type": "result_ack", "job_status": job.get("status") if job else None})
                await dispatch_pending(store, registry)
            elif "app_name" in data and "pid" in data:
                client.app_name = data.get("app_name", client.app_name)
                client.pid = data.get("pid", client.pid)
                client.metadata = data.get("metadata") or {}
                store.register_worker(client.pid, client.app_name, client.metadata)
                await websocket.send_json({"type": "registered", "client_id": client_id})
                await dispatch_pending(store, registry)
            else:
                await websocket.send_json({"type": "ack"})
    except WebSocketDisconnect:
        logger.info("Client disconnected: %s (%s)", client_id, client.app_name)
    finally:
        c = await registry.remove(client_id)
        if c and c.current_task_id:
            # Requeue the running task
            job, task = store._find_task(c.current_task_id)
            if task and task.get("status") == "running":
                now = datetime.now()
                if task.get("attempts", 0) < task.get("max_attempts", 2):
                    store.requeue_dead(now, lambda pid: False)
                logger.info("Client %s dropped while running task %s; requeued", client_id, c.current_task_id)


# ---------------------------------------------------------------------------
# Lifespan: Reaper + Registry cleanup + FastMCP
# ---------------------------------------------------------------------------
async def _cleanup_dead_clients(registry: ClientRegistry, interval_sec: int) -> None:
    """Periodically remove ClientRegistry entries whose PID is no longer alive."""
    while True:
        try:
            await asyncio.sleep(interval_sec)
            for c in await registry.all():
                if not _worker_is_alive(c.pid, c.app_name):
                    await registry.remove(c.client_id)
                    logger.info("Cleaned up dead client: %s (pid=%s, app=%s)",
                                c.client_id, c.pid, c.app_name)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Dead-client cleanup failed")


def _create_lifespan(settings: Settings, store: Store, registry: ClientRegistry):
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # --- startup diagnostics ---
        import os as _os
        no_spawn = _os.environ.get("UNIFIED_NO_SPAWN", "0")
        logger.info("=== Server starting ===")
        logger.info("  port=%s  reaper_sec=%ss  no_spawn=%s", settings.port, settings.reaper_sec, no_spawn)
        logger.info("  vsrunner=%s  exists=%s", settings.vsrunner, settings.vsrunner.is_file())
        logger.info("  VSPROJECT=%s  VSMAYA=%s", _os.environ.get("VSPROJECT", "(unset)"), _os.environ.get("VSMAYA", "(unset)"))
        logger.info("  spawn_attempts_max=%s  spawn_wait_min=%s", settings.spawn_attempts_max, settings.spawn_wait_min)
        # ---

        icon = settings.prism_root / "Scripts" / "UserInterfacesPrism" / "p_tray.ico"
        reaper = Reaper(settings, store, toast=functools.partial(notify.toast, icon=icon))
        reaper.startup()
        reaper_task = asyncio.create_task(reaper.run())
        cleanup_task = asyncio.create_task(_cleanup_dead_clients(registry, settings.reaper_sec))
        app.state.reaper = reaper
        app.state.registry = registry
        try:
            yield
        finally:
            for t in (reaper_task, cleanup_task):
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t

    return lifespan


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------
def create_app(
    settings: Settings,
    store: Store,
    registry: Optional[ClientRegistry] = None,
    enable_mcp: Optional[bool] = None,
) -> FastAPI:
    use_mcp = ENABLE_MCP if enable_mcp is None else enable_mcp
    if registry is None:
        registry = ClientRegistry()
    mcp_app = None
    base_lifespan = _create_lifespan(settings, store, registry)
    final_lifespan = base_lifespan

    if use_mcp:
        try:
            from fastmcp.utilities.lifespan import combine_lifespans

            mcp_app = _build_mcp(store, registry)
            final_lifespan = combine_lifespans(base_lifespan, mcp_app.lifespan)
            logger.info("FastMCP enabled and mounted at /mcp")
        except ImportError:
            logger.warning("ENABLE_MCP=1 but 'fastmcp' is not installed. Continuing without /mcp.")

    app = FastAPI(title="Unified Task Server", version="1.0.0", lifespan=final_lifespan)
    app.state.settings = settings
    app.state.store = store
    app.state.registry = registry
    app.state.mcp_enabled = mcp_app is not None

    if mcp_app is not None:
        app.mount("/mcp", mcp_app)

    def _require_job(job_id: str) -> dict:
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"job not found: {job_id}")
        return job

    # ---- Health & Info -----------------------------------------------------
    @app.get("/health")
    def health():
        workers = _collect_workers(store, registry)
        online = sum(1 for w in workers if w["alive"])
        return {
            "status": "ok",
            "version": "1.0.0",
            "mcp_enabled": app.state.mcp_enabled,
            "workers_online": online,
        }

    @app.get("/task_types")
    def get_task_types():
        return TASK_TYPES

    # ---- Jobs ---------------------------------------------------------------
    @app.post("/jobs")
    async def post_job(body: JobIn):
        job_id = store.create_job(
            body.kind, body.title, body.project, body.user,
            body.config, [t.model_dump() for t in body.tasks],
        )
        # Push to any idle WebSocket clients immediately
        await dispatch_pending(store, registry)
        return {"job_id": job_id}

    @app.get("/jobs")
    def list_jobs(limit: int = 50):
        return store.list_jobs(limit)

    @app.get("/jobs/{job_id}")
    def get_job(job_id: str):
        return _require_job(job_id)

    @app.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        _require_job(job_id)
        store.cancel_job(job_id)
        return {"ok": True}

    @app.post("/jobs/{job_id}/retry_failed")
    async def retry_failed(job_id: str):
        job = _require_job(job_id)

        # Reset any workers that were running failed tasks back to idle
        for t in (job.get("tasks") or []):
            if t.get("status") == "failed" and t.get("worker_pid") is not None:
                app_name = t.get("app_name", "maya")
                cid = f"{app_name.lower()}-{t['worker_pid']}"
                await registry.set_idle(cid)

        result = {"reset": store.retry_failed(job_id)}

        # Push any now-pending tasks to idle WebSocket clients
        await dispatch_pending(store, registry)
        return result

    @app.delete("/jobs/{job_id}")
    def delete_job(job_id: str):
        _require_job(job_id)
        store.delete_job(job_id)
        return {"ok": True}

    # ---- Workers ------------------------------------------------------------
    @app.get("/workers")
    def list_workers(app_name: Optional[str] = None):
        return _collect_workers(store, registry, app_name=app_name)

    @app.post("/workers/register")
    async def register_worker(body: WorkerRegisterIn):
        store.register_worker(body.pid, body.app_name, body.metadata)

        # Clean up stale ClientRegistry entries for this app (different PIDs)
        all_clients = await registry.all()
        for c in all_clients:
            if c.app_name.lower() == body.app_name.lower() and c.pid != body.pid:
                # Old worker with different PID — check if still alive
                if not _worker_is_alive(c.pid, body.app_name):
                    await registry.remove(c.client_id)
                    logger.info("Cleaned up dead client: %s (pid=%s)", c.client_id, c.pid)

        # Add/update in the live ClientRegistry
        cid = f"{body.app_name.lower()}-{body.pid}"
        existing = await registry.get(cid)
        if existing:
            existing.last_seen = datetime.now(timezone.utc).isoformat()
            existing.metadata = body.metadata or {}
            existing.status = "idle"
            existing.current_task_id = None
        else:
            client = ConnectedClient(
                client_id=cid,
                websocket=None,
                app_name=body.app_name,
                pid=body.pid,
                metadata=body.metadata or {},
                status="idle",
            )
            await registry.add(client)

        return {"ok": True}

    # ---- Tasks (TaskService / task_client.py protocol) ---------------------
    @app.post("/tasks/claim")
    async def claim(body: ClaimIn):
        store.touch_worker(body.pid)
        await registry.touch(body.pid)
        task = store.claim(body.app_name, body.pid, settings.lease_min)
        if task is None:
            return Response(status_code=204)

        # Mark the client as busy in the live registry
        cid = f"{body.app_name.lower()}-{body.pid}"
        await registry.set_busy(cid, task["id"])

        n = settings.recycle_every_n_tasks
        done = store.done_count_for_pid(body.pid) if n > 0 else 0
        out = dict(task)
        out["quit_after"] = n > 0 and done > 0 and done % n == 0
        return out

    @app.post("/tasks/{task_id}/heartbeat")
    async def heartbeat(task_id: str, body: HeartbeatIn):
        store.touch_worker(body.pid)
        await registry.touch(body.pid)
        return {"ok": store.heartbeat(task_id, body.pid, settings.lease_min)}

    @app.post("/tasks/{task_id}/complete")
    async def complete(task_id: str, body: CompleteIn):
        store.complete(task_id, body.ok, body.result, body.error)

        # Try primary: look up worker_pid from the YAML task record
        job_id = task_id.rsplit("-", 1)[0]
        job = store.get_job(job_id)
        found = False
        if job:
            for t in (job.get("tasks") or []):
                if t.get("id") == task_id and t.get("worker_pid") is not None:
                    worker_pid = t["worker_pid"]
                    app_name = t.get("app_name", "maya")
                    cid = f"{app_name.lower()}-{worker_pid}"
                    await registry.set_idle(cid)
                    found = True
                    break

        # Fallback: scan registry for any client stuck on this task_id
        if not found:
            for c in await registry.all():
                if c.current_task_id == task_id:
                    await registry.set_idle(c.client_id)
                    logger.info("Fallback: reset client %s to idle for task %s", c.client_id, task_id)
                    break

        return {"job_status": job.get("status") if job else None}

    # ---- Connected Clients (server_v2 protocol) ----------------------------
    @app.get("/clients")
    async def get_clients_list(app_name: Optional[str] = None):
        clients = await registry.all(app_name=app_name)
        return [c.to_dict() for c in clients]

    @app.get("/get_clients")
    async def get_clients_legacy():
        """Backward-compatible endpoint."""
        clients = await registry.all()
        return {c["client_id"]: c for c in [c.to_dict() for c in clients]}

    # ---- WebSocket ---------------------------------------------------------
    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket):
        await handle_ws(websocket, registry, store, settings)

    # ---- Browser UI --------------------------------------------------------
    @app.get("/ui", include_in_schema=False)
    def ui(request: Request):
        return _TEMPLATES.TemplateResponse(
            request, "jobs.html", {"request": request, "jobs": store.list_jobs(50)}
        )

    # ---- Live Dashboard (inline HTML, auto-refresh) ------------------------
    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard():
        return DASHBOARD_HTML

    return app


# ---------------------------------------------------------------------------
# Dashboard HTML (inline, auto-refreshing)
# ---------------------------------------------------------------------------
DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Unified Task Server</title>
<style>
  body { font-family: system-ui, sans-serif; background: #121417; color: #e6edf3; margin: 24px; }
  h1, h2 { margin: 0 0 12px; font-weight: 600; }
  .grid { display: grid; grid-template-columns: 1fr; gap: 24px; max-width: 1100px; }
  table { width: 100%; border-collapse: collapse; background: #1b1f24; border-radius: 8px; overflow: hidden; }
  th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid #2b313a; font-size: 14px; }
  th { background: #22272e; color: #9da7b3; }
  .pill { padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; }
  .done, .idle { background: #1b4721; color: #7ee787; }
  .running, .busy { background: #1f3d5c; color: #79c0ff; }
  .pending { background: #4d3800; color: #e3b341; }
  .failed { background: #5c1f24; color: #ff7b72; }
  .cancelled, .offline { background: #30363d; color: #8b949e; }
  button { background: #2d333b; color: #e6edf3; border: 1px solid #444c56; padding: 4px 10px; border-radius: 6px; cursor: pointer; margin-right: 4px; }
  button:hover { background: #373e47; }
</style>
</head>
<body>
  <h1>Unified Task Server</h1>
  <div class="grid">
    <div>
      <h2>Connected Clients</h2>
      <table>
        <thead><tr><th>App</th><th>PID</th><th>Status</th><th>Current Task</th><th>Last Seen</th></tr></thead>
        <tbody id="clients"></tbody>
      </table>
    </div>
    <div>
      <h2>Workers (YAML Registry)</h2>
      <table>
        <thead><tr><th>App</th><th>PID</th><th>Status</th><th>Task</th><th>Last Seen</th></tr></thead>
        <tbody id="workers"></tbody>
      </table>
    </div>
    <div>
      <h2>Jobs (Persistent History)</h2>
      <table>
        <thead><tr><th>Title</th><th>Kind</th><th>Status</th><th>Progress</th><th>Created</th><th>Actions</th></tr></thead>
        <tbody id="jobs"></tbody>
      </table>
    </div>
  </div>
<script>
async function act(url, method="POST") { await fetch(url, {method}); refresh(); }
async function refresh() {
  const [clients, workers, jobs] = await Promise.all([
    fetch("/clients").then(r => r.json()),
    fetch("/workers").then(r => r.json()),
    fetch("/jobs?limit=50").then(r => r.json())
  ]);
  document.getElementById("clients").innerHTML = clients.length ? clients.map(c =>
    `<tr><td>${c.app_name}</td><td>${c.pid}</td><td><span class="pill ${c.status}">${c.status}</span></td>` +
    `<td>${c.current_task_id || "-"}</td><td>${(c.last_seen||"").slice(0,16).replace("T"," ")}</td></tr>`
  ).join("") : `<tr><td colspan="5">No clients connected</td></tr>`;

  document.getElementById("workers").innerHTML = workers.length ? workers.map(w =>
    `<tr><td>${w.app_name}</td><td>${w.pid}</td><td><span class="pill ${w.status}">${w.status}</span></td>` +
    `<td>${(w.current_task||{}).task_type||"-"} ${(w.current_task||{}).shot||""}</td>` +
    `<td>${(w.last_seen||"").slice(0,16).replace("T"," ")}</td></tr>`
  ).join("") : `<tr><td colspan="5">No workers registered</td></tr>`;

  document.getElementById("jobs").innerHTML = jobs.length ? jobs.map(j => {
    const done = j.tasks.filter(t => t.status === "done").length;
    return `<tr><td>${j.title}</td><td>${j.kind}</td><td><span class="pill ${j.status}">${j.status}</span></td>` +
      `<td>${done}/${j.tasks.length}</td><td>${(j.created||"").slice(0,16).replace("T"," ")}</td>` +
      `<td><button onclick="act('/jobs/${j.id}/retry_failed')">Retry</button>` +
      `<button onclick="act('/jobs/${j.id}/cancel')">Cancel</button>` +
      `<button onclick="act('/jobs/${j.id}','DELETE')">Delete</button></td></tr>`;
  }).join("") : `<tr><td colspan="6">No jobs yet</td></tr>`;
}
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main() -> None:
    settings = Settings.load()
    store = Store(settings.data_dir)
    store.init()

    log_path = settings.data_dir / "service.log"
    if sys.stdout is None or sys.stderr is None:
        log = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log
        if sys.stderr is None:
            sys.stderr = log

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[file_handler])

    app = create_app(settings, store)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()