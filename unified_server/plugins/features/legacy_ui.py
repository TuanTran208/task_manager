"""Legacy Jinja2 job board feature plugin (/ui) — toggleable via entry disabled flag."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from core.context import Context

NAME = "feature.legacy_ui"
PROVIDES = ()
INJECT = {
    "http_app": True,
    "store": True,
    "ui_registry": False,
}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    templates_dir = Path(config["templates_dir"])
    templates_dir.mkdir(parents=True, exist_ok=True)
    templates = Jinja2Templates(directory=str(templates_dir))
    store = ctx.store

    router = APIRouter()

    @router.get("/ui", include_in_schema=False)
    def ui(request: Request) -> Any:
        return templates.TemplateResponse(
            request,
            "jobs.html",
            {"request": request, "jobs": store.list_jobs(50)},
        )

    ctx.on_dispose(ctx.http_app.include_router(router))
    if ctx.ui_registry is not None:
        ctx.on_dispose(
            ctx.ui_registry.register_nav(
                {
                    "id": "legacy_ui",
                    "label": "Legacy UI",
                    "href": "/ui",
                    "target": "ui",
                    "group": "tools",
                    "order": 90,
                }
            )
        )
