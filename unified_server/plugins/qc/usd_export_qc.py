"""Server-side QC plugin: verifies USD export outputs and export_manifest.yaml."""
from __future__ import annotations

import os
from typing import Any, Dict, List

from core.context import Context
from plugins.providers.qc_engine import QCIssue, QCResult, QCRule

NAME = "qc.usd_export_qc"
PROVIDES = ()
INJECT = {"qc_engine": True}

_VALID_USD_EXTS = (".usd", ".usda", ".usdc", ".usdz")


def check_usd_export(check_input: Dict[str, Any]) -> QCResult:
    result_dict = check_input.get("result") if isinstance(check_input.get("result"), dict) else {}
    has_exported_key = "exported" in check_input or "exported" in result_dict
    exported = check_input.get("exported") if "exported" in check_input else result_dict.get("exported")
    manifest = str(check_input.get("manifest") or result_dict.get("manifest") or "")
    output = str(check_input.get("output") or result_dict.get("output") or "")
    issues: List[QCIssue] = []

    if has_exported_key:
        targets = list(exported or [])
    else:
        targets = [output] if output else []

    if not targets:
        issues.append(
            QCIssue(
                code="USD_NO_EXPORTS",
                severity="error",
                message="USD export task completed without reporting any exported USD files.",
                target=str(check_input.get("scenefile") or output or ""),
            )
        )
        return QCResult(rule="usd_export_qc", passed=False, issues=issues)

    for path in targets:
        p = str(path)
        if not os.path.isfile(p):
            issues.append(
                QCIssue(
                    code="USD_FILE_NOT_FOUND",
                    severity="error",
                    message=f"Exported USD file does not exist: {p}",
                    target=p,
                )
            )
            continue
        ext = os.path.splitext(p)[1].lower()
        if ext not in _VALID_USD_EXTS:
            issues.append(
                QCIssue(
                    code="USD_INVALID_EXT",
                    severity="error",
                    message=f"Unexpected USD extension {ext!r}; expected one of {_VALID_USD_EXTS}",
                    target=p,
                )
            )
        if os.path.getsize(p) == 0:
            issues.append(
                QCIssue(
                    code="USD_EMPTY_FILE",
                    severity="error",
                    message=f"Exported USD file is 0 bytes: {p}",
                    target=p,
                )
            )

    if manifest:
        if not os.path.isfile(manifest):
            issues.append(
                QCIssue(
                    code="USD_MANIFEST_MISSING",
                    severity="error",
                    message=f"USD export manifest does not exist: {manifest}",
                    target=manifest,
                )
            )
        elif os.path.getsize(manifest) == 0:
            issues.append(
                QCIssue(
                    code="USD_MANIFEST_EMPTY",
                    severity="error",
                    message=f"USD export manifest is 0 bytes: {manifest}",
                    target=manifest,
                )
            )

    passed = not any(i.severity == "error" for i in issues)
    return QCResult(
        rule="usd_export_qc",
        passed=passed,
        issues=issues,
        metadata={"exported_count": len(targets), "manifest": manifest},
    )


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    rule = QCRule(
        name="usd_export_qc",
        version="1.0.0",
        target="server",
        app_name="Maya",
        triggers=["usd_export"],
        description="Verify exported USD files and export_manifest.yaml exist, are non-empty, and have valid USD extensions.",
        check_server=check_usd_export,
    )
    ctx.on_dispose(ctx.qc_engine.register(rule))
