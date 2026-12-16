"""WebSocket push dispatch feature plugin (/ws + dispatch_pending)."""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from core.context import Context
from plugins.providers.client_registry import ClientRegistry, ConnectedClient

logger = logging.getLogger("unified_server.plugins.ws_dispatch")

NAME = "feature.ws_dispatch"
PROVIDES = ("ws_dispatch",)
INJECT = {
    "http_app": True,
    "store": True,
    "client_registry": True,
}


class WSDispatchService:
    def __init__(self, store: Any, registry: ClientRegistry, lease_min: int = 15):
        self.store = store
        self.registry = registry
        self.lease_min = lease_min

    async def dispatch_pending(self) -> int:
        """Push pending tasks over WebSocket to idle connected clients."""
        dispatched = 0
        pending_tasks = []
        for job in self.store.list_jobs(limit=500, include_archive=False):
            if job.get("status") in ("done", "failed", "cancelled"):
                continue
            for t in job.get("tasks") or []:
                if t["status"] == "pending":
                    pending_tasks.append((job, t))

        if not pending_tasks:
            return 0

        for _job, task in pending_tasks:
            app_name = task.get("app_name", "")
            idle_clients = await self.registry.idle_by_app(app_name)
            if not idle_clients:
                continue

            client = idle_clients[0]
            task_id = task["id"]

            claimed = self.store.claim(app_name, client.pid, self.lease_min)
            if claimed is None or claimed["id"] != task_id:
                continue

            await self.registry.set_busy(client.client_id, task_id)
            try:
                await client.websocket.send_json({"type": "run_task", "task": task})
                dispatched += 1
                logger.info(
                    "Pushed task %s to client %s (%s)",
                    task_id,
                    client.client_id,
                    client.app_name,
                )
            except Exception as exc:
                logger.warning(
                    "Push failed for task %s to client %s: %s",
                    task_id,
                    client.client_id,
                    exc,
                )
                await self.registry.remove(client.client_id)

        return dispatched

    async def handle_ws(self, websocket: WebSocket) -> None:
        await websocket.accept()
        client_id = str(uuid.uuid4())
        client = ConnectedClient(client_id=client_id, websocket=websocket)
        await self.registry.add(client)
        await websocket.send_json({"type": "registration", "client_id": client_id})

        try:
            while True:
                raw = await websocket.receive_text()
                data = json.loads(raw)
                msg_type = data.get("type")

                c = await self.registry.get(client_id)
                if c:
                    c.last_seen = datetime.now(timezone.utc).isoformat()

                if msg_type == "ping":
                    await websocket.send_json({"type": "pong"})
                elif msg_type == "task_result":
                    task_id = data["task_id"]
                    ok = data.get("status", "done") in ("done", "completed", "success")
                    result = data.get("result") or {}
                    error = data.get("error")
                    self.store.complete(task_id, ok, result, error)
                    await self.registry.set_idle(client_id)
                    self.store.touch_worker(client.pid)
                    job_id = task_id.rsplit("-", 1)[0]
                    job = self.store.get_job(job_id)
                    await websocket.send_json({
                        "type": "result_ack",
                        "job_status": job.get("status") if job else None,
                    })
                    await self.dispatch_pending()
                elif "app_name" in data and "pid" in data:
                    client.app_name = data.get("app_name", client.app_name)
                    client.pid = data.get("pid", client.pid)
                    client.metadata = data.get("metadata") or {}
                    self.store.register_worker(client.pid, client.app_name, client.metadata)
                    await websocket.send_json({"type": "registered", "client_id": client_id})
                    await self.dispatch_pending()
                else:
                    await websocket.send_json({"type": "ack"})
        except WebSocketDisconnect:
            logger.info("Client disconnected: %s (%s)", client_id, client.app_name)
        finally:
            c = await self.registry.remove(client_id)
            if c and c.current_task_id:
                _job, task = self.store._find_task(c.current_task_id)
                if task and task.get("status") == "running":
                    now = datetime.now()
                    if task.get("attempts", 0) < task.get("max_attempts", 2):
                        self.store.requeue_dead(now, lambda _pid: False)
                    logger.info(
                        "Client %s dropped while running task %s; requeued",
                        client_id,
                        c.current_task_id,
                    )


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    lease_min = int(config.get("lease_min", 15))
    svc = WSDispatchService(ctx.store, ctx.client_registry, lease_min=lease_min)

    router = APIRouter()

    @router.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket) -> None:
        await svc.handle_ws(websocket)

    ctx.on_dispose(ctx.http_app.include_router(router))
    ctx.set("ws_dispatch", svc)
