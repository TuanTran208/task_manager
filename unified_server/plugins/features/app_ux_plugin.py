"""Non-invasive UX Enhancement Plugin for /app (search, status filter pills, live WS pulse, toasts).

Demonstrates the plugin-only UI modification pattern: registers CSS/JS overlays via
provider.ui_registry with ctx.on_dispose(...) so disabling this plugin immediately
restores /app to its stock showcase UI with zero core edits.
"""
from __future__ import annotations

from typing import Any, Dict

from core.context import Context

NAME = "feature.app_ux_plugin"
PROVIDES = ()
INJECT = {
    "ui_registry": True,
}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    ctx.on_dispose(
        ctx.ui_registry.register_asset(
            {
                "id": "app_ux.css",
                "kind": "css",
                "url": "/ui-ext/app-ux.css",
                "targets": ["app"],
                "order": 30,
            }
        )
    )
    ctx.on_dispose(
        ctx.ui_registry.register_asset(
            {
                "id": "app_ux.js",
                "kind": "js",
                "url": "/ui-ext/app-ux.js",
                "targets": ["app"],
                "order": 30,
            }
        )
    )
