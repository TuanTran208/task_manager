"""Task Catalog Service Broker — dynamic TASK_TYPES registration & worker handler tracking."""
from __future__ import annotations

import copy
from typing import Any, Callable, Dict, Iterable, List, Set

from core.context import Context

NAME = "provider.task_catalog"
PROVIDES = ("task_catalog",)
INJECT: Dict[str, bool] = {}

DEFAULT_TASK_TYPES: List[Dict[str, Any]] = [
    {
        "type": "playblast",
        "label": "Playblast (Maya / Prism)",
        "app_name": "Maya",
        "description": "Open scene in Maya and run Prism Playblast state.",
        "fields": [
            {"name": "scenefile", "label": "Scene File", "kind": "file", "required": True, "default": ""},
            {"name": "seq", "label": "Sequence", "kind": "text", "required": False, "default": ""},
            {"name": "shot", "label": "Shot", "kind": "text", "required": False, "default": ""},
            {"name": "expected_output_dir", "label": "Output Dir (optional)", "kind": "dir", "required": False, "default": ""},
            {"name": "force", "label": "Force Re-Playblast", "kind": "bool", "required": False, "default": False},
        ],
    },
    {
        "type": "fbx_export",
        "label": "FBX Export (Maya)",
        "app_name": "Maya",
        "description": "Export animation or rig FBX from a Maya scene.",
        "fields": [
            {"name": "scenefile", "label": "Scene File", "kind": "file", "required": True, "default": ""},
            {"name": "output_path", "label": "Output FBX Path", "kind": "file", "required": False, "default": ""},
            {"name": "seq", "label": "Sequence", "kind": "text", "required": False, "default": ""},
            {"name": "shot", "label": "Shot", "kind": "text", "required": False, "default": ""},
            {"name": "bake_anim", "label": "Bake Animation", "kind": "bool", "required": False, "default": True},
        ],
    },
    {
        "type": "qc_validate",
        "label": "QC Validate Scene (Maya)",
        "app_name": "Maya",
        "description": "Run studio QC validators on a scene file.",
        "fields": [
            {"name": "scenefile", "label": "Scene File", "kind": "file", "required": True, "default": ""},
            {"name": "seq", "label": "Sequence", "kind": "text", "required": False, "default": ""},
            {"name": "shot", "label": "Shot", "kind": "text", "required": False, "default": ""},
            {"name": "auto_fix", "label": "Auto-Fix Issues", "kind": "bool", "required": False, "default": False},
        ],
    },
    {
        "type": "unreal_import",
        "label": "Unreal Import / Sequencer Sync",
        "app_name": "Unreal",
        "description": "Import FBX/camera into Unreal Engine and update Level Sequence.",
        "fields": [
            {"name": "asset_path", "label": "Source FBX / Asset", "kind": "file", "required": True, "default": ""},
            {"name": "target_content_path", "label": "UE Content Path", "kind": "text", "required": True, "default": "/Game/Cinematics/"},
            {"name": "seq", "label": "Sequence", "kind": "text", "required": False, "default": ""},
            {"name": "shot", "label": "Shot", "kind": "text", "required": False, "default": ""},
        ],
    },
    {
        "type": "python_script",
        "label": "Run Python Script",
        "app_name": "Python",
        "description": "Execute a custom Python pipeline script.",
        "fields": [
            {"name": "script_path", "label": "Script Path (.py)", "kind": "file", "required": True, "default": ""},
            {"name": "args_json", "label": "Args (JSON)", "kind": "text", "required": False, "default": "{}"},
        ],
    },
]


class TaskCatalogService:
    """Service Broker for task schemas and live DCC worker handler discovery."""

    def __init__(self, defaults: List[Dict[str, Any]] | None = None):
        self._specs: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []
        self._worker_handlers: Dict[str, Set[str]] = {}  # app_name.lower() -> handler names
        for spec in (defaults if defaults is not None else DEFAULT_TASK_TYPES):
            self.register(spec)

    def register(self, spec: Dict[str, Any]) -> Callable[[], None]:
        """Register or replace a task type spec; returns a LIFO cleanup inverse."""
        ttype = str(spec["type"])
        prev = copy.deepcopy(self._specs.get(ttype))
        self._specs[ttype] = copy.deepcopy(spec)
        if ttype not in self._order:
            self._order.append(ttype)

        def _unregister() -> None:
            if prev is not None:
                self._specs[ttype] = prev
            else:
                self._specs.pop(ttype, None)
                if ttype in self._order:
                    self._order.remove(ttype)

        return _unregister

    def record_worker_handlers(self, app_name: str, handlers: Iterable[str]) -> None:
        key = str(app_name or "").lower()
        if not key:
            return
        self._worker_handlers[key] = {str(h) for h in handlers if h}

    def list_task_types(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for ttype in self._order:
            spec = copy.deepcopy(self._specs[ttype])
            app_key = str(spec.get("app_name") or "").lower()
            if app_key in self._worker_handlers:
                spec["available_on_worker"] = ttype in self._worker_handlers[app_key]
            out.append(spec)
        return out

    def get(self, task_type: str) -> Dict[str, Any] | None:
        spec = self._specs.get(task_type)
        return copy.deepcopy(spec) if spec is not None else None


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    svc = TaskCatalogService(defaults=config.get("defaults"))
    ctx.set("task_catalog", svc)
