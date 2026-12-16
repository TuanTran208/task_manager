"""Liveness provider plugin — PID & DCC image-name checks via psutil."""
from __future__ import annotations

from typing import Any, Dict

import psutil

import liveness as _liveness
from core.context import Context

NAME = "provider.liveness"
PROVIDES = ("liveness",)
INJECT: Dict[str, bool] = {}

DEFAULT_APP_IMAGES: Dict[str, str] = {
    "maya": "maya.exe",
    "unreal": "UnrealEditor.exe",
    "blender": "blender.exe",
    "python": "python.exe",
}


class LivenessService:
    def __init__(self, app_images: Dict[str, str] | None = None):
        self.app_images = dict(DEFAULT_APP_IMAGES)
        if app_images:
            self.app_images.update({k.lower(): v for k, v in app_images.items()})

    def pid_alive(self, pid: int, image_name: str = "maya.exe") -> bool:
        return _liveness.pid_alive(pid, image_name=image_name)

    def worker_is_alive(self, pid: int, app_name: str) -> bool:
        """Two-stage check: image-name match first, falling back to generic pid_exists."""
        image = self.app_images.get(str(app_name or "").lower())
        if image and _liveness.pid_alive(pid, image_name=image):
            return True
        try:
            return psutil.pid_exists(pid)
        except Exception:
            return False


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    svc = LivenessService(app_images=config.get("app_images"))
    ctx.set("liveness", svc)
