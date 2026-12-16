"""ClientRegistry provider plugin — ConnectedClient live tracking + dead-client cleanup."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import WebSocket

from core.context import Context

logger = logging.getLogger("unified_server.plugins.client_registry")

NAME = "provider.client_registry"
PROVIDES = ("client_registry",)
INJECT = {"liveness": True}


@dataclass
class ConnectedClient:
    client_id: str
    websocket: Optional[WebSocket]
    app_name: str = "unknown"
    pid: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)
    status: str = "idle"  # "idle" | "busy"
    current_task_id: Optional[str] = None
    connected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_seen: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    tasks_completed: int = 0
    launched_by_job: Optional[str] = None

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


class ClientRegistry:
    """Async-safe ConnectedClient registry shared across REST, WebSocket, and MCP plugins."""

    def __init__(self) -> None:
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
        async with self._lock:
            return [
                c
                for c in self._clients.values()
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


async def _cleanup_dead_clients(registry: ClientRegistry, liveness_svc: Any, interval_sec: int) -> None:
    while True:
        try:
            await asyncio.sleep(interval_sec)
            for c in await registry.all():
                if not liveness_svc.worker_is_alive(c.pid, c.app_name):
                    await registry.remove(c.client_id)
                    logger.info(
                        "Cleaned up dead client: %s (pid=%s, app=%s)",
                        c.client_id,
                        c.pid,
                        c.app_name,
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Dead-client cleanup failed")


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    registry = config.get("registry_instance") or ClientRegistry()
    interval = int(config.get("cleanup_interval_sec", 5))
    liveness_svc = ctx.liveness
    ctx.set("client_registry", registry)
    if interval > 0:
        ctx.spawn_task(
            lambda: _cleanup_dead_clients(registry, liveness_svc, interval),
            name="client_registry.cleanup",
        )
