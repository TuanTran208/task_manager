"""UI Registry Provider Plugin — LIFO-reversible broker for plugin-driven UI/UX.

Allows any Tier-3 plugin (or studio TA extension) to register navigation links,
CSS/JS asset overlays, named UI slots, UI modes (artist/develop/debug), and
browser-only HTML views (via Accept: text/html) without touching core files.
"""
from __future__ import annotations

import copy
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.context import Context

NAME = "provider.ui_registry"
PROVIDES = ("ui_registry",)
INJECT: Dict[str, bool] = {}

BrowserViewHandler = Callable[[Any, Dict[str, str]], Any]


def prefers_html(accept_header: str, query_params: Optional[Dict[str, Any]] = None) -> bool:
    """Return True only when a human browser explicitly prefers HTML over JSON.

    API clients (fetch, curl, httpx, TestClient default `*/*`) and `?format=json`
    always return False so REST JSON contracts remain 100% backwards-compatible.
    """
    if query_params and str(query_params.get("format", "")).lower() == "json":
        return False
    if not accept_header:
        return False
    accept = accept_header.lower()
    html_idx = accept.find("text/html")
    if html_idx < 0:
        return False
    json_idx = accept.find("application/json")
    if json_idx >= 0 and json_idx < html_idx:
        return False
    return True


class UIRegistryService:
    """Service broker for plugin-contributed UI navigation, assets, slots, modes, and browser views."""

    def __init__(self) -> None:
        self._nav: Dict[str, Dict[str, Any]] = {}
        self._assets: Dict[str, Dict[str, Any]] = {}
        self._slots: Dict[str, Dict[str, Any]] = {}
        self._modes: Dict[str, Dict[str, Any]] = {}
        self._browser_views: Dict[str, Tuple[int, re.Pattern[str], BrowserViewHandler]] = {}

        # Default UI modes (artist-first, with develop/debug hooks ready for future plugins)
        for default_mode in (
            {"id": "artist", "label": "Artist", "description": "Clean production view for artists", "order": 10},
            {"id": "develop", "label": "Develop", "description": "Shows plugin IDs, task types, and technical metadata", "order": 20},
            {"id": "debug", "label": "Debug", "description": "Shows Fiber realms, raw payloads, and diagnostics", "order": 30},
        ):
            self._modes[default_mode["id"]] = dict(default_mode)

    def _register_item(
        self,
        bucket: Dict[str, Dict[str, Any]],
        item: Dict[str, Any],
        key_field: str = "id",
    ) -> Callable[[], None]:
        key = str(item[key_field])
        prev = copy.deepcopy(bucket.get(key))
        bucket[key] = copy.deepcopy(item)

        def _dispose() -> None:
            if prev is not None:
                bucket[key] = prev
            else:
                bucket.pop(key, None)

        return _dispose

    def register_nav(self, item: Dict[str, Any]) -> Callable[[], None]:
        """Register a top-navigation item; returns a LIFO cleanup inverse.

        Expected keys: id, label, href, target (e.g. 'app'|'dashboard'|'plugins'|'jobs'|'ui'|'qc'),
        order (int, default 50), group (str, default 'main'), external (bool), modes (list[str]|None).
        """
        entry = {
            "id": str(item["id"]),
            "label": str(item["label"]),
            "href": str(item["href"]),
            "target": str(item.get("target") or item["id"]),
            "group": str(item.get("group") or "main"),
            "order": int(item.get("order", 50)),
            "external": bool(item.get("external", False)),
            "badge": item.get("badge"),
            "modes": list(item["modes"]) if item.get("modes") else None,
        }
        return self._register_item(self._nav, entry)

    def register_asset(self, asset: Dict[str, Any]) -> Callable[[], None]:
        """Register a CSS or JS overlay injected into matching UI pages.

        Expected keys: id, kind ('css'|'js'), url, targets (list[str], default ['*']),
        order (int, default 50), modes (list[str]|None).
        """
        kind = str(asset.get("kind") or "js").lower()
        if kind not in ("css", "js"):
            raise ValueError(f"Unsupported UI asset kind: {kind!r}")
        entry = {
            "id": str(asset["id"]),
            "kind": kind,
            "url": str(asset["url"]),
            "targets": list(asset.get("targets") or ["*"]),
            "order": int(asset.get("order", 50)),
            "modes": list(asset["modes"]) if asset.get("modes") else None,
        }
        return self._register_item(self._assets, entry)

    def register_slot(self, slot: Dict[str, Any]) -> Callable[[], None]:
        """Register an HTML or component snippet for a named UI slot (e.g. 'header.right', 'app.toolbar')."""
        entry = {
            "id": str(slot["id"]),
            "slot": str(slot["slot"]),
            "html": str(slot.get("html") or ""),
            "targets": list(slot.get("targets") or ["*"]),
            "order": int(slot.get("order", 50)),
            "modes": list(slot["modes"]) if slot.get("modes") else None,
        }
        return self._register_item(self._slots, entry)

    def register_mode(self, mode: Dict[str, Any]) -> Callable[[], None]:
        """Register or override a UI mode (e.g. 'artist', 'develop', 'debug')."""
        entry = {
            "id": str(mode["id"]),
            "label": str(mode["label"]),
            "description": str(mode.get("description") or ""),
            "order": int(mode.get("order", 50)),
        }
        return self._register_item(self._modes, entry)

    def register_browser_view(
        self,
        view_id: str,
        path_regex: str,
        handler: BrowserViewHandler,
        *,
        order: int = 50,
    ) -> Callable[[], None]:
        """Register an Accept:text/html browser view for a REST path regex.

        Returns a LIFO cleanup inverse so disabling the UI plugin restores raw JSON.
        """
        compiled = re.compile(path_regex)
        prev = self._browser_views.get(view_id)
        self._browser_views[view_id] = (int(order), compiled, handler)

        def _dispose() -> None:
            if prev is not None:
                self._browser_views[view_id] = prev
            else:
                self._browser_views.pop(view_id, None)

        return _dispose

    def resolve_browser_view(self, path: str, request: Any) -> Any:
        """Return an HTTP Response if a plugin registered an HTML view for `path`, else None."""
        ordered = sorted(self._browser_views.items(), key=lambda kv: (kv[1][0], kv[0]))
        for _vid, (_order, pattern, handler) in ordered:
            m = pattern.match(path)
            if m is not None:
                return handler(request, m.groupdict())
        return None

    def manifest(self, target: Optional[str] = None) -> Dict[str, Any]:
        """Return the active UI manifest consumed by the frontend plugin loader."""
        def _matches_target(item_targets: List[str]) -> bool:
            if not target or "*" in item_targets:
                return True
            return target in item_targets

        nav = sorted(self._nav.values(), key=lambda x: (x["order"], x["id"]))
        assets = sorted(
            [a for a in self._assets.values() if _matches_target(a["targets"])],
            key=lambda x: (x["order"], x["id"]),
        )
        slots = sorted(
            [s for s in self._slots.values() if _matches_target(s["targets"])],
            key=lambda x: (x["order"], x["id"]),
        )
        modes = sorted(self._modes.values(), key=lambda x: (x["order"], x["id"]))
        return {
            "nav": copy.deepcopy(nav),
            "assets": copy.deepcopy(assets),
            "slots": copy.deepcopy(slots),
            "modes": copy.deepcopy(modes),
            "browser_views": sorted(self._browser_views.keys()),
        }


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    svc = UIRegistryService()
    ctx.set("ui_registry", svc)
