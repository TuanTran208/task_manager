"""HTTP App provider plugin — owns FastAPI instance with reversible route/mount helpers."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.routing import Mount

from core.context import Context

NAME = "provider.http_app"
PROVIDES = ("http_app",)
INJECT: Dict[str, bool] = {}


class HttpAppService:
    """Reversible FastAPI host allowing feature plugins to mount/unmount routes via ctx.effect."""

    def __init__(self, app: FastAPI):
        self.app = app

    def _invalidate_openapi(self) -> None:
        self.app.openapi_schema = None

    def include_router(self, router: APIRouter, **kwargs: Any) -> Callable[[], None]:
        """Include a router and return a LIFO cleanup inverse that removes those exact routes."""
        before = set(id(r) for r in self.app.router.routes)
        self.app.include_router(router, **kwargs)
        added = [r for r in self.app.router.routes if id(r) not in before]
        self._invalidate_openapi()

        def _remove() -> None:
            for r in added:
                try:
                    self.app.router.routes.remove(r)
                except ValueError:
                    pass
            self._invalidate_openapi()

        return _remove

    def mount(self, path: str, subapp: Any, name: Optional[str] = None) -> Callable[[], None]:
        """Mount a sub-application and return a LIFO cleanup inverse removing the Mount."""
        mount_route = Mount(path, app=subapp, name=name)
        self.app.router.routes.append(mount_route)
        self._invalidate_openapi()

        def _remove() -> None:
            try:
                self.app.router.routes.remove(mount_route)
            except ValueError:
                pass
            self._invalidate_openapi()

        return _remove


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    app: FastAPI = config.get("app_instance") or FastAPI(
        title="Unified Task Server",
        version="1.0.0",
    )

    if not getattr(app.state, "_cors_configured", False):
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_methods=["*"],
            allow_headers=["*"],
        )
        app.state._cors_configured = True

    svc = HttpAppService(app)
    frontend_dir = config.get("frontend_dir")
    if frontend_dir:
        fdir = Path(frontend_dir)
        if fdir.is_dir() and not any(
            isinstance(r, Mount) and r.path == "/app" for r in app.router.routes
        ):
            inv = svc.mount("/app", StaticFiles(directory=str(fdir), html=True), name="frontend")
            ctx.on_dispose(inv)

    ctx.set("http_app", svc)
