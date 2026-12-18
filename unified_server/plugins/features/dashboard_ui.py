"""Ops Dashboard UI Feature Plugin (/dashboard) — extracted from job_routes for independent toggling."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from core.context import Context

NAME = "feature.dashboard_ui"
PROVIDES = ()
INJECT = {
    "http_app": True,
    "ui_registry": False,
}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    ui_ext_dir = Path(
        config.get("ui_ext_dir")
        or (Path(__file__).resolve().parents[2] / "frontend" / "ui_ext")
    )
    html_path = ui_ext_dir / "dashboard.html"

    router = APIRouter()

    @router.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
    def dashboard() -> HTMLResponse:
        if html_path.is_file():
            return HTMLResponse(html_path.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>Dashboard template not found</h1>", status_code=404)

    ctx.on_dispose(ctx.http_app.include_router(router))

    if ctx.ui_registry is not None:
        ctx.on_dispose(
            ctx.ui_registry.register_nav(
                {
                    "id": "dashboard",
                    "label": "Dashboard",
                    "href": "/dashboard",
                    "target": "dashboard",
                    "order": 20,
                }
            )
        )
