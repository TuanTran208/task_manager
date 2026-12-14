"""Toast notifications and text reports for finished jobs."""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def toast(title: str, body: str, report_path: Path | None = None, icon: Path | None = None,
          url: str | None = None) -> None:
    """Show a Windows toast. Never raises; failures are logged only."""
    try:
        import win11toast  # lazy: WinRT may be unavailable

        kwargs = {"app_id": "Studio Task Manager"}
        if icon is not None:
            kwargs["icon"] = str(icon)
        report_uri = Path(report_path).resolve().as_uri() if report_path is not None else None
        if report_uri is not None:
            kwargs["on_click"] = report_uri
        if url is not None:
            buttons = []
            if report_uri is not None:
                buttons.append({"activationType": "protocol", "arguments": report_uri,
                                "content": "Open report"})
            buttons.append({"activationType": "protocol", "arguments": url, "content": "Job board"})
            kwargs["buttons"] = buttons
        win11toast.notify(title, body, **kwargs)
    except Exception:
        logger.exception("Toast notification failed")


def _counts(job: dict) -> dict:
    c = {"passed": 0, "qc_failed": 0, "skipped": 0, "failed": 0, "cancelled": 0, "done": 0, "total": 0}
    for task in job.get("tasks", []):
        c["total"] += 1
        status = task.get("status")
        if status == "done":
            c["done"] += 1
            result = task.get("result") or {}
            if result.get("skipped"):
                c["skipped"] += 1
            elif result.get("qc") is False:
                c["qc_failed"] += 1
            else:
                c["passed"] += 1
        elif status == "failed":
            c["failed"] += 1
        elif status == "cancelled":
            c["cancelled"] += 1
    return c


def job_summary(job: dict) -> tuple[str, str]:
    c = _counts(job)
    if c["failed"] == 0:
        title = f"Batch complete ({c['total']} tasks)"
    else:
        title = f"Batch: {c['failed']} failed, {c['done']} done"
    lines = [f"Passed: {c['passed']}"]
    if c["qc_failed"] > 0:
        lines.append(f"QC failed: {c['qc_failed']}")
    if c["skipped"] > 0:
        lines.append(f"Skipped: {c['skipped']}")
    lines.append(f"Failed: {c['failed']}")
    if c["cancelled"] > 0:
        lines.append(f"Cancelled: {c['cancelled']}")
    return title, "\n".join(lines)


def _label(task: dict) -> str:
    status = task.get("status")
    if status == "done":
        result = task.get("result") or {}
        if result.get("skipped"):
            return "SKIPPED"
        return "QCFAIL" if result.get("qc") is False else "DONE"
    if status == "failed":
        return "FAIL"
    if status == "cancelled":
        return "CANCELLED"
    return "PENDING"


def write_report(job: dict, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for task in job.get("tasks", []):
        payload = task.get("payload") or {}
        output = (task.get("result") or {}).get("output") or ""
        lines.append(f"[{_label(task)}] {payload.get('seq', '')}-{payload.get('shot', '')}  {output}".rstrip())
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path