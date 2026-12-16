"""Built-in reference server-side QC plugin: verifies playblast output, versioninfo, and .qclog."""
from __future__ import annotations

import os
from typing import Any, Dict, List

from core.context import Context
from plugins.providers.qc_engine import QCIssue, QCResult, QCRule

NAME = "qc.playblast_output_qc"
PROVIDES = ()
INJECT = {"qc_engine": True}

_VALID_EXTS = (".mp4", ".mov", ".avi", ".jpg", ".png", ".exr")


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(str(path))).replace("\\", "/")


def _read_source_scene(versioninfo_path: str) -> str:
    if not os.path.isfile(versioninfo_path):
        return ""
    with open(versioninfo_path, "r", encoding="utf-8") as f:
        for line in f:
            key, sep, val = line.strip().partition(":")
            if sep and key.strip() == "Source scene":
                return val.strip().strip("'\"")
    return ""


def check_playblast_output(check_input: Dict[str, Any]) -> QCResult:
    output = str(check_input.get("output") or "")
    scenefile = str(check_input.get("scenefile") or "")
    issues: List[QCIssue] = []

    if not output:
        issues.append(
            QCIssue(
                code="PB_MISSING_OUTPUT_PATH",
                severity="error",
                message="Task completed without reporting an output file path",
                target=scenefile,
            )
        )
        return QCResult(rule="playblast_output_qc", passed=False, issues=issues)

    if not os.path.isfile(output):
        issues.append(
            QCIssue(
                code="PB_OUTPUT_NOT_FOUND",
                severity="error",
                message=f"Playblast output file does not exist: {output}",
                target=output,
            )
        )
    else:
        ext = os.path.splitext(output)[1].lower()
        if ext not in _VALID_EXTS:
            issues.append(
                QCIssue(
                    code="PB_INVALID_EXT",
                    severity="error",
                    message=f"Unexpected playblast extension {ext!r}; expected one of {_VALID_EXTS}",
                    target=output,
                )
            )
        if os.path.getsize(output) == 0:
            issues.append(
                QCIssue(
                    code="PB_EMPTY_FILE",
                    severity="error",
                    message="Playblast output file is 0 bytes",
                    target=output,
                )
            )

        # Optional versioninfo.yml cross-check when present alongside output
        vinfo = os.path.join(os.path.dirname(output), "versioninfo.yml")
        if scenefile and os.path.isfile(vinfo):
            src = _read_source_scene(vinfo)
            if src and _norm(src) != _norm(scenefile):
                issues.append(
                    QCIssue(
                        code="PB_SOURCE_MISMATCH",
                        severity="warning",
                        message=f"versioninfo.yml Source scene ({src}) differs from task scenefile ({scenefile})",
                        target=vinfo,
                    )
                )

    # Check sibling .qclog if present
    if scenefile:
        qclog = os.path.splitext(scenefile)[0] + ".qclog"
        if os.path.isfile(qclog):
            with open(qclog, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            if "Error" in content:
                issues.append(
                    QCIssue(
                        code="PB_QCLOG_ERROR",
                        severity="error",
                        message=f"Scene QC log contains Error entries: {qclog}",
                        target=qclog,
                    )
                )

    passed = not any(i.severity == "error" for i in issues)
    return QCResult(
        rule="playblast_output_qc",
        passed=passed,
        issues=issues,
        metadata={"output": output, "scenefile": scenefile},
    )


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    rule = QCRule(
        name="playblast_output_qc",
        version="1.0.0",
        target="server",
        app_name="Maya",
        triggers=["playblast"],
        description="Verify playblast output exists, is non-empty, has a valid extension, and passes versioninfo/qclog checks.",
        check_server=check_playblast_output,
    )
    ctx.on_dispose(ctx.qc_engine.register(rule))
