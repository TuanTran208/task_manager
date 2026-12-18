"""UI Shell Feature Plugin — serves /ui/manifest, /ui-ext/* assets, and browser HTML view resolver.

Enabling this plugin activates the plugin-driven UI architecture across /app, /dashboard,
/ui, /plugins, and /jobs. Disabling it cleanly tears down /ui/manifest, /ui-ext/*, and
browser content-negotiation without affecting core REST endpoints.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter
from fastapi.staticfiles import StaticFiles

from core.context import Context

NAME = "feature.ui_shell"
PROVIDES = ()
INJECT = {
    "http_app": True,
    "ui_registry": True,
}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    http_app = ctx.http_app
    ui_registry = ctx.ui_registry

    ui_ext_dir = Path(
        config.get("ui_ext_dir")
        or (Path(__file__).resolve().parents[2] / "frontend" / "ui_ext")
    )
    ui_ext_dir.mkdir(parents=True, exist_ok=True)

    # 1. Mount /ui-ext static directory reversibly
    ctx.on_dispose(
        http_app.mount("/ui-ext", StaticFiles(directory=str(ui_ext_dir), html=True), name="ui_ext")
    )

    # 2. Register core shell CSS + nav links for stock /app and AI QC Studio
    ctx.on_dispose(
        ui_registry.register_asset(
            {
                "id": "ui_shell.css",
                "kind": "css",
                "url": "/ui-ext/shell.css",
                "targets": ["*"],
                "order": 10,
            }
        )
    )
    ctx.on_dispose(
        ui_registry.register_nav(
            {
                "id": "app",
                "label": "Workspace",
                "href": "/app/",
                "target": "app",
                "order": 10,
            }
        )
    )
    ctx.on_dispose(
        ui_registry.register_nav(
            {
                "id": "qc_studio",
                "label": "AI QC Studio",
                "href": "/app/qc-studio.html",
                "target": "qc_studio",
                "group": "tools",
                "order": 80,
            }
        )
    )

    # 3. Activate reversible browser content-negotiation resolver on FastAPI app.state
    prev_resolver = getattr(http_app.app.state, "ui_browser_resolver", None)
    http_app.app.state.ui_browser_resolver = ui_registry.resolve_browser_view

    def _restore_resolver() -> None:
        http_app.app.state.ui_browser_resolver = prev_resolver

    ctx.on_dispose(_restore_resolver)

    # 4. Expose GET /ui/manifest for frontend plugin loader & TA tooling
    router = APIRouter(tags=["ui"])

    @router.get("/ui/manifest")
    def get_ui_manifest(target: Optional[str] = None) -> Dict[str, Any]:
        return ui_registry.manifest(target=target)

    ctx.on_dispose(http_app.include_router(router))
