"""Service settings: dataclass defaults, optional config.json, env overrides."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

logger = logging.getLogger(__name__)

_PATH_FIELDS = ("data_dir", "prism_root", "vsrunner")


def _default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Prism" / "unified_task_service"


def _default_prism_root() -> Path:
    # .../<prism_root>/Tools/unified_server/config.py
    return Path(__file__).resolve().parents[3]


def _default_vsrunner() -> Path:
    # Check env vars in order of priority
    for var in ("VSRUNNER", "VSRUNNER_BAT", "VSTOOLS"):
        p = os.environ.get(var, "")
        if p:
            candidate = Path(p) if p.lower().endswith(".bat") else Path(p) / "VsRunner.bat"
            if candidate.is_file():
                return candidate
    # Fallbacks: common Prism/studio paths
    for p in (
        r"C:\vsRunner.bat",
        r"C:\VsTools2\VsRunner.bat",
    ):
        if os.path.isfile(p):
            return Path(p)
    # Last resort: return the most common path even if it doesn't exist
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