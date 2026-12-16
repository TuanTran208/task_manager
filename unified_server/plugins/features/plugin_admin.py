"""Plugin administration & live Fiber inspection endpoints (/plugins)."""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException

from core.context import Context
from models import PluginReloadIn, PluginToggleIn

NAME = "feature.plugin_admin"
PROVIDES = ()
INJECT = {"http_app": True}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    reconciler = config["reconciler"]
    hmr = config.get("hmr")
    http_app = ctx.http_app

    router = APIRouter(prefix="/plugins", tags=["plugins"])

    @router.get("")
    def list_plugins() -> List[Dict[str, Any]]:
        return reconciler.snapshot()

    @router.post("/{entry_id}/toggle")
    async def toggle_plugin(entry_id: str, body: PluginToggleIn) -> Dict[str, Any]:
        try:
            actions = await reconciler.toggle_entry(entry_id, disabled=body.disabled, persist=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"ok": True, "actions": actions, "snapshot": reconciler.snapshot()}

    @router.post("/reload")
    async def reload_plugin(body: PluginReloadIn) -> Dict[str, Any]:
        if hmr is None:
            raise HTTPException(status_code=503, detail="HMR controller is not enabled")
        if body.entry_id:
            return await hmr.reload_entry(body.entry_id)
        res = await hmr.poll_once()
        return res or {"ok": True, "rolled_back": False, "reloaded": [], "error": None}

    ctx.on_dispose(http_app.include_router(router))
