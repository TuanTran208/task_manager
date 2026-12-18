"""Thin bootstrap for the Unified Studio Task Server.

Wires Tier 1 (root Context), Tier 2 (Reconciler + 3-phase HMR), and Tier 3
(declarative providers, features, and QC plugins) into FastAPI's lifespan.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from config import Settings, build_default_entries
from core.context import Context
from loader.hmr import HMRController
from loader.reconciler import Reconciler
from plugins.providers.client_registry import ClientRegistry, ConnectedClient
from plugins.providers.task_catalog import DEFAULT_TASK_TYPES as TASK_TYPES
from store import Store

logger = logging.getLogger("unified_server")

__all__ = [
    "ClientRegistry",
    "ConnectedClient",
    "TASK_TYPES",
    "create_app",
    "main",
]


def create_app(
    settings: Settings,
    store: Optional[Store] = None,
    registry: Optional[ClientRegistry] = None,
    enable_mcp: Optional[bool] = None,
    *,
    enable_hmr: bool = False,
    enable_spawn: Optional[bool] = None,
    run_reaper_loop: bool = True,
    mcp_read_only: Optional[bool] = None,
    qc_dir: Optional[Path] = None,
    qc_module_prefix: str = "plugins.qc",
) -> FastAPI:
    """Create the FastAPI application backed by the 3-tier spatiotemporal plugin runtime."""
    base_dir = Path(__file__).resolve().parent
    actual_qc_dir = Path(qc_dir) if qc_dir is not None else (base_dir / "plugins" / "qc")

    root_ctx = Context()
    reconciler = Reconciler(root_ctx, entries_path=settings.entries_path)
    hmr = HMRController(
        reconciler,
        root_dir=base_dir,
        watch_dirs=[base_dir / "plugins", actual_qc_dir],
        entries_path=settings.entries_path,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("=== Unified Task Server starting (3-tier plugin runtime) ===")
        logger.info(
            "  port=%s  reaper_sec=%ss  no_spawn=%s  hmr=%s",
            settings.port,
            settings.reaper_sec,
            os.environ.get("UNIFIED_NO_SPAWN", "0"),
            enable_hmr,
        )
        logger.info(
            "  vsrunner=%s  exists=%s",
            settings.vsrunner,
            settings.vsrunner.is_file(),
        )
        logger.info(
            "  VSPROJECT=%s  VSMAYA=%s",
            os.environ.get("VSPROJECT", "(unset)"),
            os.environ.get("VSMAYA", "(unset)"),
        )

        base_entries = build_default_entries(
            settings,
            app_instance=app,
            store_instance=store,
            registry_instance=registry,
            reconciler=reconciler,
            hmr=hmr,
            enable_mcp=enable_mcp,
            enable_spawn=enable_spawn,
            run_reaper_loop=run_reaper_loop,
            mcp_read_only=mcp_read_only,
            qc_dir=actual_qc_dir,
            qc_module_prefix=qc_module_prefix,
            root_dir=base_dir,
        )
        merged_entries = reconciler.apply_overrides(base_entries)
        await reconciler.reconcile(merged_entries)

        app.state.store = root_ctx.get("store")
        app.state.registry = root_ctx.get("client_registry")
        app.state.reaper = root_ctx.get("reaper")
        app.state.qc_engine = root_ctx.get("qc_engine")

        hmr_task: Optional[asyncio.Task] = None
        if enable_hmr:
            hmr_task = asyncio.create_task(hmr.watch_loop(), name="loader.hmr.watch")

        try:
            yield
        finally:
            if hmr_task is not None:
                hmr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hmr_task
            await reconciler.stop_all()

    app = FastAPI(title="Unified Task Server", version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state._cors_configured = True
    app.state.settings = settings
    app.state.root_ctx = root_ctx
    app.state.reconciler = reconciler
    app.state.hmr = hmr
    app.state.mcp_enabled = False
    app.state.ui_browser_resolver = None

    from plugins.providers.ui_registry import prefers_html

    @app.middleware("http")
    async def _ui_browser_view_middleware(request, call_next):
        resolver = getattr(app.state, "ui_browser_resolver", None)
        if (
            resolver is not None
            and request.method == "GET"
            and prefers_html(request.headers.get("accept", ""), request.query_params)
        ):
            resp = resolver(request.url.path, request)
            if resp is not None:
                return resp
        return await call_next(request)
    return app


def main() -> None:
    settings = Settings.load()
    settings.data_dir.mkdir(parents=True, exist_ok=True)

    log_path = settings.data_dir / "service.log"
    if sys.stdout is None or sys.stderr is None:
        log = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log
        if sys.stderr is None:
            sys.stderr = log

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.basicConfig(level=logging.INFO, handlers=[file_handler])

    use_hmr = os.environ.get("UNIFIED_HMR", "1") == "1"
    app = create_app(settings, enable_hmr=use_hmr)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
