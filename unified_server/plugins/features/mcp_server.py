"""Optional FastMCP AI endpoint feature plugin (/mcp) with dynamic lifespan & AI-QC tools."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.context import Context
from plugins.features.job_routes import collect_workers

logger = logging.getLogger("unified_server.plugins.mcp_server")

NAME = "feature.mcp_server"
PROVIDES = ()
INJECT = {
    "http_app": True,
    "store": True,
    "client_registry": True,
    "liveness": True,
    "task_catalog": True,
    "qc_engine": False,
}


def _build_mcp_app(
    store: Any,
    registry: Any,
    liveness_svc: Any,
    task_catalog: Any,
    qc_engine: Any,
) -> Any:
    from fastmcp import FastMCP

    mcp = FastMCP("Unified Task Server")

    @mcp.tool
    def list_connected_workers(app_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """List connected DCC/engine apps and whether they are idle, busy, or offline."""
        return collect_workers(store, liveness_svc, app_name=app_name)

    @mcp.tool
    def list_task_types() -> List[Dict[str, Any]]:
        """List supported background task types and their required payload fields."""
        return task_catalog.list_task_types()

    @mcp.tool
    def submit_playblast(
        scene_path: str,
        seq: str = "",
        shot: str = "",
        project: str = "",
        user: str = "",
        title: str = "",
        expected_output_dir: str = "",
    ) -> Dict[str, Any]:
        """Submit a Maya playblast job. Reaper will auto-launch Maya if no worker is running."""
        job_title = title or f"Playblast: {Path(scene_path).name}"
        payload: Dict[str, Any] = {"scenefile": scene_path, "seq": seq, "shot": shot}
        if expected_output_dir:
            payload["expected_output_dir"] = expected_output_dir
        job_id = store.create_job(
            kind="playblast",
            title=job_title,
            project=project or os.environ.get("VSPROJECT", "default"),
            user=user or os.environ.get("USERNAME", "artist"),
            config={"source": "mcp"},
            tasks=[{"type": "playblast", "app_name": "Maya", "payload": payload, "max_attempts": 2}],
        )
        return {"job_id": job_id, "job": store.get_job(job_id)}

    @mcp.tool
    def submit_job(
        kind: str,
        title: str,
        tasks: List[Dict[str, Any]],
        project: str = "",
        user: str = "",
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Submit a generic multi-task job."""
        job_id = store.create_job(
            kind=kind,
            title=title,
            project=project or os.environ.get("VSPROJECT", "default"),
            user=user or os.environ.get("USERNAME", "artist"),
            config=config or {"source": "mcp"},
            tasks=tasks,
        )
        return {"job_id": job_id, "job": store.get_job(job_id)}

    @mcp.tool
    def list_recent_jobs(limit: int = 20) -> List[Dict[str, Any]]:
        """List recent jobs and their statuses from persistent YAML history."""
        return store.list_jobs(limit=limit)

    @mcp.tool
    def get_job_status(job_id: str) -> Dict[str, Any]:
        """Get full status, per-task attempts, errors, and output paths for a job."""
        job = store.get_job(job_id)
        if job is None:
            return {"error": f"job not found: {job_id}"}
        return job

    @mcp.tool
    def retry_failed_job(job_id: str) -> Dict[str, Any]:
        """Reset failed tasks in a job back to pending."""
        return {"job_id": job_id, "reset": store.retry_failed(job_id)}

    @mcp.tool
    def cancel_job(job_id: str) -> Dict[str, Any]:
        """Cancel pending tasks in a job."""
        store.cancel_job(job_id)
        return {"job_id": job_id, "ok": True}

    @mcp.tool
    async def list_clients(app_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """List live ConnectedClient entries (WebSocket + HTTP workers)."""
        clients = await registry.all(app_name=app_name)
        return [c.to_dict() for c in clients]

    # ---- AI-QC tools (staging + dry-run + inspection; human approval remains manual) ----
    if qc_engine is not None and qc_engine.manager is not None:
        mgr = qc_engine.manager

        @mcp.tool
        def list_qc_plugins() -> List[Dict[str, Any]]:
            """List all production and staging QC plugins, their Fiber states, and dry-run verdicts."""
            return mgr.list_all_plugins()

        @mcp.tool
        def get_qc_plugin_status(name: str) -> Dict[str, Any]:
            """Inspect one QC plugin's state, dry-run verdict, and any HMR error for self-repair."""
            st = mgr.get_plugin_status(name)
            return st if st is not None else {"error": f"QC plugin not found: {name}"}

        @mcp.tool
        async def propose_qc_plugin(name: str, source_code: str, description: str = "") -> Dict[str, Any]:
            """Validate AST and load an AI-generated QC plugin into the isolated qc_staging realm."""
            return await mgr.propose(name, source_code, description=description)

        @mcp.tool
        async def dry_run_qc_plugin(name: str, sample_input: Dict[str, Any]) -> Dict[str, Any]:
            """Run a staging QC plugin against sample_input to verify it before human approval."""
            return await mgr.dry_run(name, sample_input)

        @mcp.tool
        def run_qc_on_job(job_id: str, rule_names: Optional[List[str]] = None) -> Dict[str, Any]:
            """Run approved production server-side QC rules on a job's output."""
            job = store.get_job(job_id)
            if job is None:
                return {"error": f"job not found: {job_id}"}
            tasks = job.get("tasks") or []
            t0 = tasks[0] if tasks else {}
            payload = t0.get("payload") or {}
            res = t0.get("result") or {}
            return qc_engine.run_server_rules(
                {
                    "job_id": job_id,
                    "scenefile": payload.get("scenefile", ""),
                    "output": res.get("output", ""),
                    "seq": payload.get("seq", ""),
                    "shot": payload.get("shot", ""),
                    "payload": payload,
                },
                rule_names=rule_names,
            )

    return mcp.http_app(path="/")


async def apply(ctx: Context, config: Dict[str, Any]) -> None:
    http_app = ctx.http_app
    try:
        mcp_app = _build_mcp_app(
            ctx.store,
            ctx.client_registry,
            ctx.liveness,
            ctx.task_catalog,
            ctx.qc_engine,
        )
    except ImportError:
        logger.warning("ENABLE_MCP=1 but 'fastmcp' is not installed. Continuing without /mcp.")
        http_app.app.state.mcp_enabled = False
        return

    # Run FastMCP's lifespan inside ONE dedicated Task so AnyIO task groups &
    # ContextVars enter and exit in the exact same asyncio Task/Context even
    # across Fiber start/stop/HMR reloads.
    ready = asyncio.Event()
    stop_evt = asyncio.Event()
    startup_err: List[BaseException] = []

    async def _run_mcp_lifespan() -> None:
        try:
            async with mcp_app.lifespan(http_app.app):
                http_app.app.state.mcp_enabled = True
                ready.set()
                await stop_evt.wait()
        except BaseException as exc:
            if not ready.is_set():
                startup_err.append(exc)
                ready.set()
            else:
                logger.exception("FastMCP lifespan exited with error")
        finally:
            http_app.app.state.mcp_enabled = False

    lifespan_task = asyncio.create_task(_run_mcp_lifespan(), name="feature.mcp_server.lifespan")
    await ready.wait()
    if startup_err:
        with contextlib.suppress(Exception):
            await lifespan_task
        raise startup_err[0]

    async def _teardown_lifespan() -> None:
        stop_evt.set()
        with contextlib.suppress(asyncio.CancelledError):
            await lifespan_task

    ctx.on_dispose(_teardown_lifespan)
    ctx.on_dispose(http_app.mount("/mcp", mcp_app, name="mcp"))
    logger.info("FastMCP plugin mounted at /mcp")
