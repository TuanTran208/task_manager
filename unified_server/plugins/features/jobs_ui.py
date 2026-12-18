"""Job Explorer & Detail UI Feature Plugin (/jobs & /jobs/{id} browser views + /ui/jobs).

Leaves GET /jobs and GET /jobs/{id} JSON 100% intact for API/CLI clients while rendering
a filterable job explorer and deep-linked job/QC detail view when opened in a browser.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from core.context import Context

NAME = "feature.jobs_ui"
PROVIDES = ()
INJECT = {
    "http_app": True,
    "ui_registry": True,
}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    ui_ext_dir = Path(
        config.get("ui_ext_dir")
        or (Path(__file__).resolve().parents[2] / "frontend" / "ui_ext")
    )
    html_path = ui_ext_dir / "jobs.html"

    def _render_html(_request: Any = None, _params: Dict[str, str] | None = None) -> HTMLResponse:
        if html_path.is_file():
            return HTMLResponse(html_path.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>Jobs UI not found</h1>", status_code=404)

    router = APIRouter()

    @router.get("/ui/jobs", response_class=HTMLResponse, include_in_schema=False)
    def ui_jobs_page() -> HTMLResponse:
        return _render_html()

    ctx.on_dispose(ctx.http_app.include_router(router))
    ctx.on_dispose(
        ctx.ui_registry.register_browser_view("jobs_ui.list", r"^/jobs/?$", _render_html, order=20)
    )
    ctx.on_dispose(
        ctx.ui_registry.register_browser_view(
            "jobs_ui.detail",
            r"^/jobs/(?P<job_id>[^/]+)/?$",
            _render_html,
            order=25,
        )
    )
    ctx.on_dispose(
        ctx.ui_registry.register_nav(
            {
                "id": "jobs",
                "label": "Jobs",
                "href": "/jobs",
                "target": "jobs",
                "order": 30,
            }
        )
    )
