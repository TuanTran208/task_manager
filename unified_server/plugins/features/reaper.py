"""Reaper feature plugin — 5s crash recovery, optional auto-spawner, stall checks & finalizer."""
from __future__ import annotations

import logging
from typing import Any, Dict

from core.context import Context
from reaper import Reaper

logger = logging.getLogger("unified_server.plugins.reaper")

NAME = "feature.reaper"
PROVIDES = ("reaper",)
INJECT = {
    "store": True,
    "liveness": True,
    "notifier": True,
    "spawner": False,  # optional: disabling spawner skips auto-spawn cleanly
}


class _PluginReaper(Reaper):
    def __init__(self, *args: Any, spawn_enabled: bool = True, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._spawn_enabled = spawn_enabled

    def _spawn_gate(self, active: list) -> None:
        if not self._spawn_enabled:
            return
        super()._spawn_gate(active)


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    settings = config["settings"]
    store = ctx.store
    liveness_svc = ctx.liveness
    notifier_svc = ctx.notifier
    spawner_svc = ctx.spawner  # None when spawner entry is disabled

    spawn_fn = (
        spawner_svc.spawn_maya
        if spawner_svc is not None
        else (lambda *_a, **_kw: -1)
    )
    reaper = _PluginReaper(
        settings,
        store,
        alive=liveness_svc.pid_alive,
        spawn=spawn_fn,
        toast=notifier_svc.toast,
        spawn_enabled=spawner_svc is not None,
    )
    reaper.startup()
    ctx.set("reaper", reaper)
    if config.get("run_loop", True):
        ctx.spawn_task(reaper.run, name="feature.reaper.loop")
    logger.info(
        "Reaper feature active (reaper_sec=%ss, spawn_enabled=%s)",
        settings.reaper_sec,
        spawner_svc is not None,
    )
