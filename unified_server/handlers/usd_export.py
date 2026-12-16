"""Maya USD export handler -- plugs in TuanTran208/usd-workflow without modifying it.

Runs inside Maya's embedded Python on the main thread via maya_worker.py.
Zero external dependencies at import time: stdlib only at module top level;
maya.cmds and usd_pipeline are imported lazily inside run().
"""
from __future__ import print_function

import os
import sys


def _clean_path(val):
    if not val:
        return ""
    return str(val).strip().strip('"').strip("'").replace("\\", "/")


def _parse_csv_or_list(val):
    if val is None or val == "":
        return None
    if isinstance(val, (list, tuple)):
        items = [str(x).strip() for x in val if str(x).strip()]
        return items or None
    items = [part.strip() for part in str(val).split(",") if part.strip()]
    return items or None


def _parse_frame_range(val):
    if val is None or val == "":
        return None
    if isinstance(val, (list, tuple)) and len(val) == 2:
        return (float(val[0]), float(val[1]))
    text = str(val).strip()
    for sep in ("-", ":", ","):
        if sep in text:
            parts = [p.strip() for p in text.split(sep, 1)]
            if len(parts) == 2 and parts[0] and parts[1]:
                return (float(parts[0]), float(parts[1]))
    raise ValueError("Invalid frame_range {!r}; expected 'start-end' or [start, end]".format(val))


def _ensure_usd_workflow_on_path(workflow_path=""):
    """Make an unmodified checkout of usd-workflow importable on sys.path."""
    raw = _clean_path(workflow_path or os.environ.get("USD_WORKFLOW_PATH", ""))
    if not raw:
        return
    candidates = [raw]
    src_dir = os.path.join(raw, "src")
    if os.path.isdir(os.path.join(src_dir, "usd_pipeline")):
        candidates.insert(0, src_dir)
    for entry in candidates:
        if os.path.isdir(entry) and entry not in sys.path:
            sys.path.insert(0, entry)


def _import_usd_module(submodule_name, workflow_path=""):
    """Import a module from usd_pipeline (supports both `usd_pipeline.*` and `src.usd_pipeline.*`)."""
    _ensure_usd_workflow_on_path(workflow_path)
    last_err = None
    for pkg in ("usd_pipeline", "src.usd_pipeline"):
        full_name = "{}.{}".format(pkg, submodule_name)
        try:
            __import__(full_name)
            return sys.modules[full_name]
        except ImportError as exc:
            last_err = exc
    raise ImportError(
        "Could not import usd_pipeline.{}. Set USD_WORKFLOW_PATH to your usd-workflow checkout "
        "or install usd-workflow into Maya's Python environment. ({})".format(submodule_name, last_err)
    )


def run(payload, ctx):
    """Execute a USD export inside Maya's main thread using usd-workflow.

    Args:
        payload: dict with scenefile, output_dir (or target_path), pipeline_step, etc.
        ctx: PrismCore (pcore) or None.
    """
    import maya.cmds as cmds

    scenefile = _clean_path(payload.get("scenefile"))
    if not scenefile:
        raise ValueError("usd_export payload missing required 'scenefile'")

    workflow_path = _clean_path(payload.get("usd_workflow_path"))
    export_mod = _import_usd_module("export_maya_to_usd", workflow_path)

    mode = str(payload.get("mode") or "assets").strip().lower()
    pipeline_step = str(payload.get("pipeline_step") or "layout").strip() or "layout"
    output_dir = _clean_path(payload.get("output_dir"))
    target_path = _clean_path(payload.get("target_path"))
    namespaces = _parse_csv_or_list(payload.get("namespaces"))
    selection = _parse_csv_or_list(payload.get("selection"))
    config_path = _clean_path(payload.get("config_path")) or None
    prefix = str(payload.get("prefix") or "")
    extension = str(payload.get("extension") or ".usd")
    restore_scene = bool(payload.get("restore_scene", True))
    write_manifest = bool(payload.get("write_manifest", True))
    frame_range = _parse_frame_range(payload.get("frame_range"))
    shot_table_path = _clean_path(payload.get("shot_table_path"))
    sequence = str(payload.get("sequence") or "").strip()

    old_prompt = cmds.file(q=True, prompt=True)
    try:
        cmds.file(prompt=False)
        cmds.file(scenefile, open=True, force=True)

        written_shot_table = ""
        if shot_table_path and sequence:
            shot_table_mod = _import_usd_module("maya_shot_table", workflow_path)
            table = shot_table_mod.write_shot_table(shot_table_path, sequence)
            written_shot_table = shot_table_path
            if frame_range is None and getattr(table, "start", None) is not None and getattr(table, "end", None) is not None:
                frame_range = (float(table.start), float(table.end))

        exported = []
        manifest_path = ""

        if mode == "assets":
            if not output_dir:
                raise ValueError("usd_export mode='assets' requires 'output_dir'")
            exported = list(
                export_mod.export_assets(
                    output_dir,
                    namespaces=namespaces,
                    pipeline_step=pipeline_step,
                    config=config_path,
                    selection=selection,
                    prefix=prefix,
                    extension=extension,
                    restore_scene=restore_scene,
                    write_manifest=write_manifest,
                    frame_range=frame_range,
                )
                or []
            )
            if write_manifest:
                candidate = os.path.join(output_dir, "{}export_manifest.yaml".format(prefix))
                if os.path.isfile(candidate):
                    manifest_path = candidate.replace("\\", "/")
        elif mode == "asset":
            if not target_path:
                raise ValueError("usd_export mode='asset' requires 'target_path'")
            ns = namespaces[0] if namespaces else None
            out = export_mod.export_asset(
                ns,
                target_path,
                pipeline_step=pipeline_step,
                config=config_path,
                restore_scene=restore_scene,
                frame_range=frame_range,
            )
            if out:
                exported = [out]
        elif mode == "combined":
            if not target_path or not namespaces:
                raise ValueError("usd_export mode='combined' requires 'target_path' and 'namespaces'")
            out = export_mod.export_combined(
                namespaces,
                target_path,
                pipeline_step=pipeline_step,
                config=config_path,
                selection=selection,
                restore_scene=restore_scene,
                frame_range=frame_range,
            )
            if out:
                exported = [out]
        else:
            raise ValueError("Unknown usd_export mode {!r}; expected 'assets', 'asset', or 'combined'".format(mode))

        primary_output = manifest_path or (exported[0] if exported else (target_path or output_dir))
        return {
            "output": primary_output,
            "output_dir": output_dir,
            "manifest": manifest_path,
            "exported": exported,
            "shot_table": written_shot_table,
            "pipeline_step": pipeline_step,
            "mode": mode,
            "qc": True,
        }
    finally:
        cmds.file(prompt=old_prompt)
