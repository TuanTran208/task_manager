"""Notifier provider plugin — Windows 11 toast notifications and text job reports."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import notify as _notify
from core.context import Context

NAME = "provider.notifier"
PROVIDES = ("notifier",)
INJECT: Dict[str, bool] = {}


class NotifierService:
    def __init__(self, icon: Optional[Path] = None):
        self.icon = icon

    def toast(
        self,
        title: str,
        body: str,
        report_path: Optional[Path] = None,
        icon: Optional[Path] = None,
        url: Optional[str] = None,
    ) -> None:
        _notify.toast(title, body, report_path=report_path, icon=icon or self.icon, url=url)

    def write_report(self, job: dict, path: Path) -> Path:
        return _notify.write_report(job, path)

    def job_summary(self, job: dict) -> Tuple[str, str]:
        return _notify.job_summary(job)


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    settings = config.get("settings")
    icon = None
    if settings is not None:
        icon = settings.prism_root / "Scripts" / "UserInterfacesPrism" / "p_tray.ico"
    ctx.set("notifier", NotifierService(icon=icon))
