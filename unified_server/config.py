"""Service settings and declarative Tier-2 plugin entry tree builder."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, List, Optional

logger = logging.getLogger(__name__)

_PATH_FIELDS = ("data_dir", "prism_root", "vsrunner")


def _default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Prism" / "unified_task_service"


def _default_prism_root() -> Path:
    # .../<prism_root>/Tools/unified_server/config.py
    return Path(__file__).resolve().parents[3]


def _default_vsrunner() -> Path:
    for var in ("VSRUNNER", "VSRUNNER_BAT", "VSTOOLS"):
        p = os.environ.get(var, "")
        if p:
            candidate = Path(p) if p.lower().endswith(".bat") else Path(p) / "VsRunner.bat"
            if candidate.is_file():
                return candidate
    for p in (
        r"C:\vsRunner.bat",
        r"C:\VsTools2\VsRunner.bat",
    ):
        if os.path.isfile(p):
            return Path(p)
    return Path(r"C:\vsRunner.bat")


@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 4100
    data_dir: Path = field(default_factory=_default_data_dir)
    prism_root: Path = field(default_factory=_default_prism_root)
    vsrunner: Path = field(default_factory=_default_vsrunner)
    lease_min: int = 15
    heartbeat_sec: int = 60
    max_attempts: int = 2
    spawn_attempts_max: int = 3
    spawn_wait_min: int = 10
    stall_notify_min: int = 60
    recycle_every_n_tasks: int = 0
    workers_per_app: int = 1
    reaper_sec: int = 5

    @property
    def report_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def entries_path(self) -> Path:
        return self.data_dir / "entries.yml"

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        cfg_path = s.data_dir / "config.json"
        if cfg_path.is_file():
            try:
                raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                logger.exception("Ignoring unreadable %s", cfg_path)
                raw = {}
            if isinstance(raw, dict):
                known = {f.name for f in fields(cls)}
                for key, value in raw.items():
                    if key not in known:
                        continue
                    setattr(s, key, Path(value) if key in _PATH_FIELDS else value)
        port = os.environ.get("UNIFIED_TASK_SERVICE_PORT")
        if port:
            s.port = int(port)
        root = os.environ.get("PRISM_ROOT")
        if root:
            s.prism_root = Path(root)
        return s


def build_default_entries(
    settings: Settings,
    *,
    app_instance: Any,
    store_instance: Any = None,
    registry_instance: Any = None,
    reconciler: Any = None,
    hmr: Any = None,
    enable_mcp: Optional[bool] = None,
    enable_spawn: Optional[bool] = None,
    run_reaper_loop: bool = True,
    mcp_read_only: Optional[bool] = None,
    qc_dir: Optional[Path] = None,
    qc_module_prefix: str = "plugins.qc",
    root_dir: Optional[Path] = None,
) -> List[Any]:
    """Build the declarative Tier-2 EntryConfig tree for unified_server."""
    from loader.reconciler import EntryConfig
    from plugins.providers.qc_engine import QC_STAGING_REALM

    base_dir = Path(root_dir) if root_dir is not None else Path(__file__).resolve().parent
    actual_qc_dir = Path(qc_dir) if qc_dir is not None else (base_dir / "plugins" / "qc")

    use_mcp = (
        os.environ.get("ENABLE_MCP", "1") == "1"
        if enable_mcp is None
        else bool(enable_mcp)
    )
    use_mcp_ro = (
        os.environ.get("MCP_READ_ONLY", "0") == "1"
        if mcp_read_only is None
        else bool(mcp_read_only)
    )
    use_spawn = (
        os.environ.get("UNIFIED_NO_SPAWN", "0") != "1"
        if enable_spawn is None
        else bool(enable_spawn)
    )

    entries: List[EntryConfig] = [
        # ---- Tier 3 Infrastructure Providers (default production realm) ----
        EntryConfig(
            id="provider.store",
            url="plugins.providers.store",
            config={
                "data_dir": str(settings.data_dir),
                "store_instance": store_instance,
            },
        ),
        EntryConfig(
            id="provider.liveness",
            url="plugins.providers.liveness",
        ),
        EntryConfig(
            id="provider.spawner",
            url="plugins.providers.spawner",
            config={"settings": settings},
            disabled=not use_spawn,
        ),
        EntryConfig(
            id="provider.notifier",
            url="plugins.providers.notifier",
            config={"settings": settings},
        ),
        EntryConfig(
            id="provider.client_registry",
            url="plugins.providers.client_registry",
            config={
                "registry_instance": registry_instance,
                "cleanup_interval_sec": settings.reaper_sec if run_reaper_loop else 0,
            },
        ),
        EntryConfig(
            id="provider.http_app",
            url="plugins.providers.http_app",
            config={
                "app_instance": app_instance,
                "frontend_dir": str(base_dir / "frontend"),
            },
        ),
        EntryConfig(
            id="provider.task_catalog",
            url="plugins.providers.task_catalog",
        ),
        EntryConfig(
            id="provider.ui_registry",
            url="plugins.providers.ui_registry",
        ),
        EntryConfig(
            id="provider.qc_engine",
            url="plugins.providers.qc_engine",
            config={
                "attach_manager": True,
                "reconciler": reconciler,
                "hmr": hmr,
                "qc_dir": str(actual_qc_dir),
                "module_prefix": qc_module_prefix,
            },
        ),
        EntryConfig(
            id="provider.qc_ai_generator",
            url="plugins.providers.qc_ai_generator",
        ),
        # ---- Isolated QC Staging Realm Group (ctx.isolate sandbox) ----
        EntryConfig(
            id="group.qc_staging",
            isolate={
                "store": QC_STAGING_REALM,
                "qc_engine": QC_STAGING_REALM,
            },
            stage="staging",
            children=[
                EntryConfig(
                    id="provider.store.qc_staging",
                    url="plugins.providers.store",
                    config={"data_dir": str(settings.data_dir)},
                ),
                EntryConfig(
                    id="provider.qc_engine.qc_staging",
                    url="plugins.providers.qc_engine",
                ),
            ],
        ),
        # ---- Tier 3 Feature Plugins ----
        EntryConfig(
            id="feature.reaper",
            url="plugins.features.reaper",
            config={"settings": settings, "run_loop": run_reaper_loop},
        ),
        EntryConfig(
            id="feature.ws_dispatch",
            url="plugins.features.ws_dispatch",
            config={"lease_min": settings.lease_min},
        ),
        EntryConfig(
            id="feature.job_routes",
            url="plugins.features.job_routes",
            config={"settings": settings},
        ),
        EntryConfig(
            id="feature.qc_routes",
            url="plugins.features.qc_routes",
        ),
        EntryConfig(
            id="feature.plugin_admin",
            url="plugins.features.plugin_admin",
            config={"reconciler": reconciler, "hmr": hmr},
        ),
        EntryConfig(
            id="feature.legacy_ui",
            url="plugins.features.legacy_ui",
            config={"templates_dir": str(base_dir / "templates")},
        ),
        EntryConfig(
            id="feature.ui_shell",
            url="plugins.features.ui_shell",
            config={"ui_ext_dir": str(base_dir / "frontend" / "ui_ext")},
        ),
        EntryConfig(
            id="feature.app_ux_plugin",
            url="plugins.features.app_ux_plugin",
        ),
        EntryConfig(
            id="feature.dashboard_ui",
            url="plugins.features.dashboard_ui",
            config={"ui_ext_dir": str(base_dir / "frontend" / "ui_ext")},
        ),
        EntryConfig(
            id="feature.plugins_ui",
            url="plugins.features.plugins_ui",
            config={"ui_ext_dir": str(base_dir / "frontend" / "ui_ext")},
        ),
        EntryConfig(
            id="feature.jobs_ui",
            url="plugins.features.jobs_ui",
            config={"ui_ext_dir": str(base_dir / "frontend" / "ui_ext")},
        ),
        EntryConfig(
            id="feature.mcp_server",
            url="plugins.features.mcp_server",
            disabled=not use_mcp,
            intercept=["read_only_store"] if use_mcp_ro else [],
        ),
        # ---- Built-in Production QC Plugins ----
        EntryConfig(
            id="qc.playblast_output_qc",
            url="plugins.qc.playblast_output_qc",
            stage="production",
        ),
    ]
    return entries
