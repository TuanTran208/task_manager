"""USD Export & Assembly feature plugin -- plugs in TuanTran208/usd-workflow without modifying it.

Registers the `usd_export` task schema in TaskCatalog (auto-rendered in /app) and
exposes reversible `/usd/*` endpoints for job inspection and non-Maya USD assembly
(`scaffold_shot`, `add_animation`, `scaffold_sequence`, `rebuild_sequence_animation`).
"""
from __future__ import annotations

import asyncio
import importlib
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from core.context import Context

NAME = "feature.usd_export"
PROVIDES = ()
INJECT = {
    "http_app": True,
    "task_catalog": True,
    "store": True,
}

USD_EXPORT_SPEC: Dict[str, Any] = {
    "type": "usd_export",
    "label": "USD Export (Maya / usd-workflow)",
    "app_name": "Maya",
    "description": "Export namespaced Maya assets to USD via usd-workflow (export_assets / export_asset / export_combined).",
    "fields": [
        {"name": "scenefile", "label": "Scene File", "kind": "file", "required": True, "default": ""},
        {"name": "output_dir", "label": "Output Directory", "kind": "dir", "required": True, "default": ""},
        {"name": "pipeline_step", "label": "Pipeline Step (layout / animation)", "kind": "text", "required": False, "default": "layout"},
        {"name": "namespaces", "label": "Namespaces (comma-separated, blank = all)", "kind": "text", "required": False, "default": ""},
        {"name": "frame_range", "label": "Frame Range (e.g. 1001-1100)", "kind": "text", "required": False, "default": ""},
        {"name": "prefix", "label": "Filename Prefix", "kind": "text", "required": False, "default": ""},
        {"name": "config_path", "label": "Export Config YAML (optional)", "kind": "file", "required": False, "default": ""},
        {"name": "shot_table_path", "label": "Shot Table YAML (optional, layout)", "kind": "file", "required": False, "default": ""},
        {"name": "sequence", "label": "Sequence Name (with Shot Table)", "kind": "text", "required": False, "default": ""},
        {"name": "write_manifest", "label": "Write export_manifest.yaml", "kind": "bool", "required": False, "default": True},
        {"name": "restore_scene", "label": "Restore Scene After Export", "kind": "bool", "required": False, "default": True},
    ],
}


class ScaffoldShotRequest(BaseModel):
    shot_dir: str
    shot_name: str
    manifest: Optional[str] = None
    version: Optional[str] = None
    frame_range: Optional[Tuple[float, float]] = None
    fps: Optional[float] = None


class AddAnimationRequest(BaseModel):
    shot_dir: str
    shot_name: str
    manifest: Optional[str] = None
    version: Optional[str] = None


class ScaffoldSequenceRequest(BaseModel):
    seq_dir: str
    seq_name: str
    shot_table: str
    layout_manifest: str
    version: Optional[str] = None


class RebuildSequenceAnimRequest(BaseModel):
    seq_dir: str
    seq_name: str


def _resolve_workflow_path(config: Dict[str, Any]) -> str:
    raw = str(config.get("workflow_path") or os.environ.get("USD_WORKFLOW_PATH") or "").strip()
    return raw.strip('"').strip("'")


def _ensure_workflow_on_sys_path(workflow_path: str) -> None:
    if not workflow_path:
        return
    base = Path(workflow_path)
    candidates = [base]
    src_dir = base / "src"
    if (src_dir / "usd_pipeline").is_dir():
        candidates.insert(0, src_dir)
    for entry in candidates:
        s = str(entry)
        if entry.is_dir() and s not in sys.path:
            sys.path.insert(0, s)


def _import_usd_submodule(submodule: str, workflow_path: str):
    _ensure_workflow_on_sys_path(workflow_path)
    last_err: Optional[Exception] = None
    for pkg in ("usd_pipeline", "src.usd_pipeline"):
        try:
            return importlib.import_module(f"{pkg}.{submodule}")
        except ImportError as exc:
            last_err = exc
    raise HTTPException(
        status_code=503,
        detail=(
            f"usd-workflow module 'usd_pipeline.{submodule}' is not available on this server. "
            f"Install usd-workflow (with usd-core) or set USD_WORKFLOW_PATH. ({last_err})"
        ),
    )


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    # 1. Register dynamic form schema (picked up automatically by /task_types and /app)
    ctx.on_dispose(ctx.task_catalog.register(USD_EXPORT_SPEC))

    # 2. Mount reversible /usd/* REST routes
    router = APIRouter(prefix="/usd", tags=["usd"])

    @router.get("/status")
    def usd_status() -> Dict[str, Any]:
        wf_path = _resolve_workflow_path(config)
        _ensure_workflow_on_sys_path(wf_path)
        available: Dict[str, bool] = {}
        for mod_name in ("scaffold_shot", "scaffold_sequence", "export_maya_to_usd"):
            ok = False
            for pkg in ("usd_pipeline", "src.usd_pipeline"):
                try:
                    importlib.import_module(f"{pkg}.{mod_name}")
                    ok = True
                    break
                except ImportError:
                    continue
            available[mod_name] = ok
        return {
            "plugin": NAME,
            "workflow_path": wf_path,
            "modules": available,
        }

    @router.get("/recent")
    def recent_usd_jobs(limit: int = 50) -> List[Dict[str, Any]]:
        jobs = ctx.store.list_jobs(limit=None)
        usd_jobs = [
            j for j in jobs
            if j.get("kind") == "usd_export"
            or any(t.get("type") == "usd_export" for t in (j.get("tasks") or []))
        ]
        return usd_jobs[:limit] if limit >= 0 else usd_jobs

    @router.post("/scaffold_shot")
    async def api_scaffold_shot(req: ScaffoldShotRequest) -> Dict[str, Any]:
        mod = _import_usd_submodule("scaffold_shot", _resolve_workflow_path(config))
        try:
            result_path = await asyncio.to_thread(
                mod.scaffold_shot,
                req.shot_dir,
                req.shot_name,
                manifest=req.manifest,
                version=req.version,
                frame_range=req.frame_range,
                fps=req.fps,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "path": str(result_path)}

    @router.post("/add_animation")
    async def api_add_animation(req: AddAnimationRequest) -> Dict[str, Any]:
        mod = _import_usd_submodule("scaffold_shot", _resolve_workflow_path(config))
        try:
            result_path = await asyncio.to_thread(
                mod.add_animation,
                req.shot_dir,
                req.shot_name,
                manifest=req.manifest,
                version=req.version,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "path": str(result_path)}

    @router.post("/scaffold_sequence")
    async def api_scaffold_sequence(req: ScaffoldSequenceRequest) -> Dict[str, Any]:
        mod = _import_usd_submodule("scaffold_sequence", _resolve_workflow_path(config))
        try:
            result_path = await asyncio.to_thread(
                mod.scaffold_sequence,
                req.seq_dir,
                req.seq_name,
                req.shot_table,
                req.layout_manifest,
                version=req.version,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "path": str(result_path)}

    @router.post("/rebuild_sequence_animation")
    async def api_rebuild_sequence_animation(req: RebuildSequenceAnimRequest) -> Dict[str, Any]:
        mod = _import_usd_submodule("scaffold_sequence", _resolve_workflow_path(config))
        try:
            result_path = await asyncio.to_thread(
                mod.rebuild_sequence_animation,
                req.seq_dir,
                req.seq_name,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "path": str(result_path)}

    ctx.on_dispose(ctx.http_app.include_router(router))
