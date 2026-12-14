"""Process liveness checks."""
from __future__ import annotations

import psutil


def pid_alive(pid: int, image_name: str = "maya.exe") -> bool:
    """True if `pid` exists and its image name matches `image_name` (case-insensitive).

    The name check guards against Windows PID reuse by an unrelated process.
    """
    try:
        if not psutil.pid_exists(pid):
            return False
        return psutil.Process(pid).name().lower() == image_name.lower()
    except psutil.Error:
        return False