"""DCC-side QC validation handler for maya_worker.py (pure stdlib + lazy maya.cmds).

Executes server-approved DCC QC checks inside Maya's main thread. Each check
entry carries ``{name, script, sha256, params}``; the script's SHA-256 digest is
verified before execution, and ``check(cmds, ctx, payload)`` runs inside a
restricted namespace returning ``{passed, issues, auto_fixed}``.
"""
from __future__ import print_function

import hashlib
import os
import traceback

_SAFE_BUILTINS = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "filter": filter,
    "float": float,
    "int": int,
    "isinstance": isinstance,
    "len": len,
    "list": list,
    "map": map,
    "max": max,
    "min": min,
    "range": range,
    "round": round,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
}


def verify_script_sha256(script, expected_sha256):
    """Return True iff script's UTF-8 SHA-256 hex digest matches expected_sha256."""
    if not expected_sha256:
        return False
    actual = hashlib.sha256(script.encode("utf-8")).hexdigest()
    return actual == str(expected_sha256)


def execute_check_spec(check_spec, cmds, ctx, payload):
    """Verify hash and execute one DCC check spec, returning a normalized result dict."""
    name = str(check_spec.get("name") or "unnamed_qc")
    script = str(check_spec.get("script") or "")
    expected_sha = str(check_spec.get("sha256") or "")

    if not verify_script_sha256(script, expected_sha):
        return {
            "rule": name,
            "passed": False,
            "issues": [{
                "code": "QC_HASH_MISMATCH",
                "severity": "error",
                "message": "Refused to execute DCC QC script '{}': SHA-256 verification failed".format(name),
                "target": str(payload.get("scenefile") or ""),
                "auto_fixable": False,
            }],
            "auto_fixed": 0,
        }

    ns = {"__builtins__": dict(_SAFE_BUILTINS)}
    try:
        exec(compile(script, "<qc:{}>".format(name), "exec"), ns, ns)  # noqa: S102
        fn = ns.get("check")
        if not callable(fn):
            raise AttributeError("DCC QC script '{}' must define check(cmds, ctx, payload)".format(name))
        merged_payload = dict(payload or {})
        merged_payload.update(check_spec.get("params") or {})
        out = fn(cmds, ctx, merged_payload)
        if not isinstance(out, dict):
            raise TypeError("check() must return a dict with {passed, issues, auto_fixed}")
        return {
            "rule": name,
            "passed": bool(out.get("passed", True)),
            "issues": list(out.get("issues") or []),
            "auto_fixed": int(out.get("auto_fixed", 0)),
        }
    except Exception as exc:
        return {
            "rule": name,
            "passed": False,
            "issues": [{
                "code": "QC_DCC_RUNTIME_ERROR",
                "severity": "error",
                "message": "{}: {}".format(type(exc).__name__, exc),
                "target": str(payload.get("scenefile") or ""),
                "auto_fixable": False,
            }],
            "auto_fixed": 0,
            "traceback": traceback.format_exc(),
        }


def run(payload, ctx, cmds=None):
    """Run approved DCC QC checks on ``payload['scenefile']`` inside Maya's main thread."""
    scenefile = str(payload.get("scenefile") or "")
    checks = list(payload.get("checks") or [])

    if cmds is None:
        import maya.cmds as _cmds
        cmds = _cmds

    opened = False
    old_prompt = None
    if scenefile and hasattr(cmds, "file"):
        old_prompt = cmds.file(q=True, prompt=True)
        cmds.file(prompt=False)
        cmds.file(scenefile, open=True, force=True)
        opened = True

    results = []
    all_issues = []
    total_fixed = 0
    overall_passed = True

    try:
        for spec in checks:
            res = execute_check_spec(spec, cmds, ctx, payload)
            results.append(res)
            all_issues.extend(res.get("issues") or [])
            total_fixed += int(res.get("auto_fixed", 0))
            if not res.get("passed", False):
                overall_passed = False
    finally:
        if opened and old_prompt is not None:
            cmds.file(prompt=old_prompt)

    return {
        "output": scenefile,
        "qc": overall_passed,
        "issues": all_issues,
        "auto_fixed": total_fixed,
        "checks_run": [r["rule"] for r in results],
        "results": results,
    }
