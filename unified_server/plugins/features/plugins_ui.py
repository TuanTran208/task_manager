"""Plugin & Fiber Manager UI Feature Plugin (/plugins browser view + /ui/plugins).

Leaves GET /plugins JSON 100% intact for API/CLI clients while rendering an interactive
Fiber inspector, live toggle switches, and HMR reload controls when opened in a browser.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from core.context import Context

NAME = "feature.plugins_ui"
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
    html_path = ui_ext_dir / "plugins.html"

    def _render_html(_request: Any = None, _params: Dict[str, str] | None = None) -> HTMLResponse:
        if html_path.is_file():
            return HTMLResponse(html_path.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>Plugins UI not found</h1>", status_code=404)

    router = APIRouter()

    @router.get("/ui/plugins", response_class=HTMLResponse, include_in_schema=False)
    def ui_plugins_page() -> HTMLResponse:
        return _render_html()

    ctx.on_dispose(ctx.http_app.include_router(router))
    ctx.on_dispose(
        ctx.ui_registry.register_browser_view("plugins_ui", r"^/plugins/?$", _render_html, order=20)
    )
    ctx.on_dispose(
        ctx.ui_registry.register_nav(
            {
                "id": "plugins",
                "label": "Plugins",
                "href": "/plugins",
                "target": "plugins",
                "order": 40,
            }
        )
    )
