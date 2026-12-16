"""Launch Maya through the studio VsRunner launcher."""
from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

from config import Settings

logger = logging.getLogger(__name__)


class SpawnError(RuntimeError):
    """Raised when Maya cannot be launched."""


def spawn_maya(settings: Settings, job_id: str, extra_env: dict,
               project: str | None = None, vsmaya: str | None = None) -> int:
    """Start Maya via VsRunner (no shell) and return the launcher pid.

    `project` / `vsmaya` come from the submitted job; each falls back to the
    service's own VSPROJECT / VSMAYA environment when not given.
    """
    raw_project = (project or "").strip().strip('"').strip("'")
    if not raw_project or raw_project.lower() == "default":
        raw_project = (os.environ.get("VSPROJECT") or "").strip().strip('"').strip("'")
    project = raw_project
    if not project:
        raise SpawnError("VSPROJECT is not set; cannot launch Maya")
    vsmaya = (vsmaya or os.environ.get("VSMAYA", "")).strip().strip('"').strip("'")
    cmd = [str(settings.vsrunner), project, vsmaya.lower()]
    env = dict(os.environ)
    env.update({
        "APP_STATUS": "READY",
        "CINEMATIC_MOD": "True",
        "PRISM_ROOT": str(settings.prism_root),
        "PRISM_TASK_SERVICE_URL": f"http://{settings.host}:{settings.port}",
        "UNIFIED_SPAWNED_BY_SERVER": "1",
        "UNIFIED_TASK_JOB_ID": job_id,
        "UNIFIED_WORKER_SCRIPT": str(Path(__file__).resolve().parent / "maya_worker.py"),
    })
    env.update(extra_env or {})
    try:
        proc = subprocess.Popen(
            cmd,
            env=env,
            shell=False,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    except OSError as exc:
        raise SpawnError(f"Failed to launch {cmd[0]}: {exc}") from exc
    logger.info("Spawned Maya launcher pid=%s cmd=%s for job %s", proc.pid, cmd, job_id)
    return proc.pid