"""Spawner provider plugin — wraps VsRunner.bat Maya auto-spawning."""
from __future__ import annotations

from typing import Any, Dict, Optional

import spawner as _spawner
from config import Settings
from core.context import Context

NAME = "provider.spawner"
PROVIDES = ("spawner",)
INJECT: Dict[str, bool] = {}


class SpawnerService:
    def __init__(self, settings: Settings):
        self.settings = settings

    def spawn_maya(
        self,
        settings: Optional[Settings],
        job_id: str,
        extra_env: dict,
        project: Optional[str] = None,
        vsmaya: Optional[str] = None,
    ) -> int:
        return _spawner.spawn_maya(
            settings or self.settings,
            job_id,
            extra_env,
            project=project,
            vsmaya=vsmaya,
        )


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    settings = config["settings"]
    ctx.set("spawner", SpawnerService(settings))
