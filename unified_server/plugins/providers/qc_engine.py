"""AI-Driven QC Engine Provider — Service Broker, AST Safety Guard, Staging & Promotion."""
from __future__ import annotations

import ast
import copy
import hashlib
import logging
import os
import re
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence

from core.context import Context, DEFAULT_REALM

logger = logging.getLogger("unified_server.plugins.qc_engine")

NAME = "provider.qc_engine"
PROVIDES = ("qc_engine",)
INJECT: Dict[str, bool] = {}

QC_STAGING_REALM = "qc_staging"
_QC_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,48}$")

_DISALLOWED_IMPORTS = frozenset({
    "subprocess",
    "ctypes",
    "socket",
    "http",
    "urllib",
    "shutil",
    "importlib",
    "multiprocessing",
    "signal",
    "pty",
    "webbrowser",
    "ftplib",
    "smtplib",
})

_DISALLOWED_BUILTINS = frozenset({
    "eval",
    "exec",
    "__import__",
    "compile",
})

_DISALLOWED_ATTR_CALLS = frozenset({
    "system",
    "popen",
    "remove",
    "unlink",
    "rmdir",
    "rmtree",
    "removedirs",
    "replace",
    "rename",
})


class QCValidationError(ValueError):
    """Raised when candidate QC plugin source fails AST or name validation."""


class StaleDryRunError(RuntimeError):
    """Raised when approve() is called after the QC plugin file changed since dry_run."""


def validate_qc_name(name: str) -> str:
    if not isinstance(name, str) or not _QC_NAME_RE.match(name):
        raise QCValidationError(
            f"Invalid QC plugin name {name!r}; must match {_QC_NAME_RE.pattern}"
        )
    return name


def validate_qc_source(source: str) -> None:
    """Static AST pre-check rejecting syntax errors, disallowed imports, and destructive calls."""
    if not isinstance(source, str) or not source.strip():
        raise QCValidationError("QC plugin source cannot be empty")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise QCValidationError(f"SyntaxError at line {exc.lineno}: {exc.msg}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top in _DISALLOWED_IMPORTS:
                    raise QCValidationError(f"Disallowed import in QC plugin: {alias.name!r}")
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".", 1)[0]
            if top in _DISALLOWED_IMPORTS:
                raise QCValidationError(f"Disallowed import in QC plugin: {node.module!r}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id in _DISALLOWED_BUILTINS:
                    raise QCValidationError(f"Disallowed builtin call in QC plugin: {node.func.id}()")
                if node.func.id == "open":
                    # Block explicit write/append/exclusive modes
                    mode_arg = None
                    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                        mode_arg = node.args[1].value
                    for kw in node.keywords:
                        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                            mode_arg = kw.value.value
                    if isinstance(mode_arg, str) and any(ch in mode_arg for ch in ("w", "a", "x", "+")):
                        raise QCValidationError(
                            f"Write mode open(..., mode={mode_arg!r}) is disallowed in QC plugins"
                        )
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr in _DISALLOWED_ATTR_CALLS:
                    raise QCValidationError(
                        f"Disallowed destructive call in QC plugin: .{node.func.attr}()"
                    )


@dataclass
class QCIssue:
    code: str
    severity: Literal["error", "warning", "info"]
    message: str
    target: str = ""
    auto_fixable: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "target": self.target,
            "auto_fixable": self.auto_fixable,
        }


@dataclass
class QCResult:
    rule: str
    passed: bool
    issues: List[QCIssue] = field(default_factory=list)
    auto_fixed: int = 0
    duration_ms: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule": self.rule,
            "passed": self.passed,
            "issues": [i.to_dict() for i in self.issues],
            "auto_fixed": self.auto_fixed,
            "duration_ms": round(self.duration_ms, 2),
            "metadata": copy.deepcopy(self.metadata),
        }


@dataclass
class QCRule:
    name: str
    version: str = "1.0.0"
    target: Literal["server", "dcc"] = "server"
    app_name: Optional[str] = None
    triggers: List[str] = field(default_factory=lambda: ["manual"])
    description: str = ""
    fields: List[Dict[str, Any]] = field(default_factory=list)
    check_server: Optional[Callable[[Dict[str, Any]], QCResult]] = None
    dcc_script: Optional[str] = None
    build_dcc_payload: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
    sha256: str = ""

    def __post_init__(self) -> None:
        if self.dcc_script and not self.sha256:
            self.sha256 = hashlib.sha256(self.dcc_script.encode("utf-8")).hexdigest()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "target": self.target,
            "app_name": self.app_name,
            "triggers": list(self.triggers),
            "description": self.description,
            "fields": copy.deepcopy(self.fields),
            "sha256": self.sha256,
        }


class QCEngineService:
    """Per-realm QC Service Broker (isolated between 'default' production and 'qc_staging')."""

    def __init__(self, realm: str = DEFAULT_REALM):
        self.realm = realm
        self._rules: Dict[str, QCRule] = {}
        self.manager: Optional["QCPluginManager"] = None

    def register(self, rule: QCRule) -> Callable[[], None]:
        # Normalize accidental "qc." prefix (LLMs often pass name=NAME where NAME="qc.<id>")
        if rule.name.startswith("qc."):
            rule.name = rule.name[3:]
        prev = self._rules.get(rule.name)
        self._rules[rule.name] = rule

        def _unregister() -> None:
            if prev is not None:
                self._rules[rule.name] = prev
            else:
                self._rules.pop(rule.name, None)

        return _unregister

    def get_rule(self, name: str) -> Optional[QCRule]:
        norm = name[3:] if name.startswith("qc.") else name
        return self._rules.get(norm)

    def list_rules(self, *, target: Optional[str] = None) -> List[Dict[str, Any]]:
        rules = list(self._rules.values())
        if target:
            rules = [r for r in rules if r.target == target]
        return [r.to_dict() for r in sorted(rules, key=lambda r: r.name)]

    def run_server_rules(
        self,
        check_input: Dict[str, Any],
        *,
        rule_names: Optional[Sequence[str]] = None,
        trigger: Optional[str] = None,
    ) -> Dict[str, Any]:
        selected: List[QCRule] = []
        for rule in self._rules.values():
            if rule.target != "server" or rule.check_server is None:
                continue
            if rule_names is not None and rule.name not in rule_names:
                continue
            if trigger is not None and trigger not in rule.triggers:
                continue
            selected.append(rule)

        results: List[Dict[str, Any]] = []
        all_issues: List[Dict[str, Any]] = []
        overall_passed = True

        for rule in sorted(selected, key=lambda r: r.name):
            t0 = time.perf_counter()
            try:
                res = rule.check_server(check_input)
                if not isinstance(res, QCResult):
                    raise TypeError(f"QC rule {rule.name!r} must return QCResult")
                res.duration_ms = (time.perf_counter() - t0) * 1000.0
            except Exception as exc:
                res = QCResult(
                    rule=rule.name,
                    passed=False,
                    issues=[
                        QCIssue(
                            code="QC_RUNTIME_ERROR",
                            severity="error",
                            message=f"{type(exc).__name__}: {exc}",
                            target=str(check_input.get("scenefile") or check_input.get("output") or ""),
                        )
                    ],
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    metadata={"traceback": traceback.format_exc()},
                )
            if not res.passed:
                overall_passed = False
            d = res.to_dict()
            results.append(d)
            all_issues.extend(d["issues"])

        return {
            "realm": self.realm,
            "passed": overall_passed,
            "rules_run": [r["rule"] for r in results],
            "issues": all_issues,
            "results": results,
        }

    def build_dcc_tasks(
        self,
        *,
        scenefile: str,
        seq: str = "",
        shot: str = "",
        rule_names: Optional[Sequence[str]] = None,
        auto_fix: bool = False,
        extra_params: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Build qc_validate task dicts for approved DCC-target QC rules."""
        checks: List[Dict[str, Any]] = []
        app_name = "Maya"
        for rule in sorted(self._rules.values(), key=lambda r: r.name):
            if rule.target != "dcc":
                continue
            if rule_names is not None and rule.name not in rule_names:
                continue
            app_name = rule.app_name or app_name
            params = dict(extra_params or {})
            if rule.build_dcc_payload is not None:
                params.update(rule.build_dcc_payload({
                    "scenefile": scenefile,
                    "seq": seq,
                    "shot": shot,
                    "auto_fix": auto_fix,
                    **params,
                }))
            script = rule.dcc_script or ""
            sha = hashlib.sha256(script.encode("utf-8")).hexdigest() if script else rule.sha256
            checks.append({
                "name": rule.name,
                "version": rule.version,
                "script": script,
                "sha256": sha,
                "params": params,
            })

        if not checks:
            return []

        return [{
            "type": "qc_validate",
            "app_name": app_name,
            "max_attempts": 2,
            "payload": {
                "scenefile": scenefile.replace("\\", "/"),
                "seq": seq,
                "shot": shot,
                "auto_fix": auto_fix,
                "checks": checks,
            },
        }]


class QCPluginManager:
    """Coordinates propose -> staging dry_run -> manual approve -> production promotion."""

    def __init__(
        self,
        *,
        root_ctx: Context,
        reconciler: Any,
        hmr: Any,
        qc_dir: Path,
        module_prefix: str = "plugins.qc",
    ):
        self.root_ctx = root_ctx
        self.reconciler = reconciler
        self.hmr = hmr
        self.qc_dir = Path(qc_dir)
        self.module_prefix = module_prefix

    def _entry_id(self, name: str) -> str:
        return f"qc.{name}"

    def _file_path(self, name: str) -> Path:
        return self.qc_dir / f"{name}.py"

    def _file_sha256(self, path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def staging_engine(self) -> Optional[QCEngineService]:
        return self.root_ctx.isolate("qc_engine", QC_STAGING_REALM).get("qc_engine")

    def production_engine(self) -> Optional[QCEngineService]:
        return self.root_ctx.get("qc_engine")

    def list_all_plugins(self) -> List[Dict[str, Any]]:
        prod = self.production_engine()
        stag = self.staging_engine()
        rows: List[Dict[str, Any]] = []
        for snap in self.reconciler.snapshot():
            if not snap["id"].startswith("qc."):
                continue
            qc_name = snap["id"][3:]
            rule = (
                (prod.get_rule(qc_name) if prod else None)
                if snap["stage"] == "production"
                else (stag.get_rule(qc_name) if stag else None)
            )
            fpath = self._file_path(qc_name)
            live_sha = self._file_sha256(fpath) if fpath.is_file() else None
            meta = snap.get("meta") or {}
            rows.append({
                "id": snap["id"],
                "name": qc_name,
                "stage": snap["stage"],
                "disabled": snap["disabled"],
                "state": snap["state"],
                "isolate": snap["isolate"],
                "intercept": snap["intercept"],
                "last_error": snap["last_error"],
                "live_sha256": live_sha,
                "dry_run_passed": bool(meta.get("dry_run_passed", False)),
                "dry_run_sha256": meta.get("dry_run_sha256"),
                "approved_by": meta.get("approved_by"),
                "last_dry_run": meta.get("last_dry_run"),
                "rule": rule.to_dict() if rule else None,
            })
        return rows

    def get_plugin_status(self, name: str) -> Optional[Dict[str, Any]]:
        for row in self.list_all_plugins():
            if row["name"] == name:
                return row
        return None

    async def propose(
        self,
        name: str,
        source_code: str,
        *,
        description: str = "",
    ) -> Dict[str, Any]:
        """Validate AST, write plugins/qc/<name>.py, and load into isolated qc_staging realm."""
        from loader.reconciler import EntryConfig

        validate_qc_name(name)
        validate_qc_source(source_code)

        self.qc_dir.mkdir(parents=True, exist_ok=True)
        path = self._file_path(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(source_code, encoding="utf-8")
        os.replace(tmp, path)
        sha = self._file_sha256(path)

        eid = self._entry_id(name)
        existing = self.reconciler.get_entry(eid)
        entry = EntryConfig(
            id=eid,
            url=f"{self.module_prefix}.{name}",
            config={},
            disabled=False,
            stage="staging",
            isolate={"store": QC_STAGING_REALM, "qc_engine": QC_STAGING_REALM},
            intercept=["read_only_store", "noop_spawner", "noop_notifier"],
            meta={
                "qc_name": name,
                "description": description,
                "code_sha256": sha,
                "dry_run_passed": False,
                "dry_run_sha256": None,
                "last_dry_run": None,
            },
        )
        await self.reconciler.upsert_entry(entry, persist=True)
        if existing is not None and self.hmr is not None:
            hmr_res = await self.hmr.reload_entry(eid)
            if not hmr_res.get("ok"):
                return {
                    "ok": False,
                    "plugin": self.get_plugin_status(name),
                    "hmr": hmr_res,
                }

        status = self.get_plugin_status(name)
        return {
            "ok": bool(status and status["state"] == "active"),
            "plugin": status,
        }

    async def dry_run(self, name: str, sample_input: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a proposed/loaded QC plugin in its realm and persist the dry-run verdict."""
        eid = self._entry_id(name)
        entry = self.reconciler.get_entry(eid)
        if entry is None:
            raise KeyError(f"QC plugin not found: {name!r}")

        engine = (
            self.production_engine()
            if entry.stage == "production"
            else self.staging_engine()
        )
        if engine is None:
            raise RuntimeError(f"QC engine unavailable for stage {entry.stage!r}")
        rule = engine.get_rule(name)
        if rule is None:
            raise RuntimeError(
                f"QC plugin {name!r} is not active in {entry.stage!r} realm "
                f"(last_error={self.reconciler.get_fiber(eid).last_error if self.reconciler.get_fiber(eid) else None})"
            )

        path = self._file_path(name)
        live_sha = self._file_sha256(path) if path.is_file() else rule.sha256

        if rule.target == "server":
            report = engine.run_server_rules(sample_input, rule_names=[name])
            passed = bool(report["passed"])
            result_dict = report["results"][0] if report["results"] else {
                "rule": name,
                "passed": False,
                "issues": [],
            }
        else:
            from handlers.qc_validate import execute_check_spec

            class _DryRunMockCmds:
                """Safe mock maya.cmds for instant DCC dry-run validation without Maya."""

                def __init__(self, scene_cfg: Dict[str, Any]):
                    self._cfg = scene_cfg or {}

                def ls(self, *args: Any, **kwargs: Any) -> List[str]:
                    t = kwargs.get("type")
                    by_type = self._cfg.get("nodes_by_type") or {
                        "transform": ["persp", "cam_main", "hero_grp"],
                        "camera": ["perspShape", "cam_mainShape"],
                        "mesh": ["hero_geoShape"],
                        "unknown": [],
                    }
                    if t:
                        return list(by_type.get(t, []))
                    return list(by_type.get("transform", []))

                def objExists(self, obj: str) -> bool:
                    return True

                def getAttr(self, attr: str, *_a: Any, **_kw: Any) -> Any:
                    attrs = self._cfg.get("attrs") or {}
                    if attr in attrs:
                        return attrs[attr]
                    low = str(attr).lower()
                    if "enabled" in low or "panzoom" in low:
                        return False
                    if "zoom" in low:
                        return 1.0
                    return 0.0

                def keyframe(self, attr: str, *args: Any, **kwargs: Any) -> Any:
                    keys = self._cfg.get("keyframes") or {}
                    if kwargs.get("keyframeCount") or kwargs.get("kc"):
                        return int(keys.get(attr, 0))
                    return []

                def listHistory(self, node: str, *_a: Any, **_kw: Any) -> List[str]:
                    return [node]

                def listRelatives(self, node: str, *_a: Any, **_kw: Any) -> List[str]:
                    return []

                def listConnections(self, node: str, *_a: Any, **_kw: Any) -> List[str]:
                    return []

                def file(self, *args: Any, **kwargs: Any) -> Any:
                    if kwargs.get("q") and kwargs.get("sn"):
                        return str(sample_input.get("scenefile") or "sample.ma")
                    return True

                def __getattr__(self, _name: str) -> Callable[..., Any]:
                    return lambda *_a, **_kw: []

            t0 = time.perf_counter()
            issues: List[QCIssue] = []
            passed = True
            meta: Dict[str, Any] = {"target": "dcc", "simulated_maya": True}
            try:
                if rule.dcc_script:
                    ast.parse(rule.dcc_script)
                tasks = engine.build_dcc_tasks(
                    scenefile=str(sample_input.get("scenefile") or "sample.ma"),
                    seq=str(sample_input.get("seq") or ""),
                    shot=str(sample_input.get("shot") or ""),
                    rule_names=[name],
                    auto_fix=bool(sample_input.get("auto_fix", False)),
                )
                if not tasks:
                    passed = False
                    issues.append(QCIssue("DCC_EMPTY", "error", "Rule produced no DCC task"))
                else:
                    spec = tasks[0]["payload"]["checks"][0]
                    mock_cmds = _DryRunMockCmds(sample_input.get("mock_scene") or {})
                    exec_res = execute_check_spec(spec, mock_cmds, None, tasks[0]["payload"])
                    passed = bool(exec_res.get("passed", False))
                    for raw_iss in exec_res.get("issues") or []:
                        issues.append(
                            QCIssue(
                                code=str(raw_iss.get("code") or "QC_DCC"),
                                severity=raw_iss.get("severity") if raw_iss.get("severity") in ("error", "warning", "info") else "error",
                                message=str(raw_iss.get("message") or ""),
                                target=str(raw_iss.get("target") or ""),
                                auto_fixable=bool(raw_iss.get("auto_fixable", False)),
                            )
                        )
                    if exec_res.get("traceback"):
                        meta["traceback"] = exec_res["traceback"]
            except Exception as exc:
                passed = False
                issues.append(QCIssue("DCC_DRY_RUN_ERROR", "error", f"{type(exc).__name__}: {exc}"))
            result_dict = QCResult(
                rule=name,
                passed=passed,
                issues=issues,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                metadata=meta,
            ).to_dict()

        updated = copy.deepcopy(entry)
        updated.meta["dry_run_passed"] = passed
        updated.meta["dry_run_sha256"] = live_sha
        updated.meta["last_dry_run"] = result_dict
        await self.reconciler.upsert_entry(updated, persist=True)
        return {
            "passed": passed,
            "sha256": live_sha,
            "result": result_dict,
        }

    async def approve(self, name: str, *, approved_by: str = "ta") -> Dict[str, Any]:
        """Promote a dry-run-verified staging QC plugin into the production realm."""
        eid = self._entry_id(name)
        entry = self.reconciler.get_entry(eid)
        if entry is None:
            raise KeyError(f"QC plugin not found: {name!r}")

        if not entry.meta.get("dry_run_passed"):
            raise QCValidationError(
                f"QC plugin {name!r} must pass dry_run before approval"
            )

        path = self._file_path(name)
        if not path.is_file():
            raise FileNotFoundError(f"QC plugin source missing: {path}")

        live_sha = self._file_sha256(path)
        expected_sha = entry.meta.get("dry_run_sha256")
        if not expected_sha or live_sha != expected_sha:
            raise StaleDryRunError(
                f"QC plugin {name!r} changed on disk since last passing dry_run "
                f"(expected {expected_sha}, got {live_sha}); re-run dry_run first"
            )

        promoted = copy.deepcopy(entry)
        promoted.stage = "production"
        promoted.disabled = False
        promoted.isolate = {}
        promoted.intercept = []
        promoted.meta["approved_by"] = approved_by
        promoted.meta["approved_sha256"] = live_sha
        await self.reconciler.upsert_entry(promoted, persist=True)
        return {
            "ok": True,
            "plugin": self.get_plugin_status(name),
        }

    async def disable(self, name: str) -> Dict[str, Any]:
        eid = self._entry_id(name)
        if self.reconciler.get_entry(eid) is None:
            raise KeyError(f"QC plugin not found: {name!r}")
        await self.reconciler.toggle_entry(eid, disabled=True, persist=True)
        return {"ok": True, "plugin": self.get_plugin_status(name)}

    def read_source(self, name: str) -> Optional[str]:
        path = self._file_path(name)
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8")

    _BUILTIN_QC_PLUGINS = frozenset({"playblast_output_qc", "usd_export_qc"})

    async def delete(self, name: str) -> Dict[str, Any]:
        """Remove a generated QC plugin entry and delete its file from disk."""
        if name in self._BUILTIN_QC_PLUGINS:
            raise QCValidationError(f"Built-in plugin {name!r} cannot be deleted (disable it instead)")
        eid = self._entry_id(name)
        entry = self.reconciler.get_entry(eid)
        if entry is None:
            raise KeyError(f"QC plugin not found: {name!r}")
        await self.reconciler.remove_entry(eid, persist=True)
        import sys as _sys
        _sys.modules.pop(entry.url, None)
        path = self._file_path(name)
        if path.is_file():
            path.unlink()
        return {"ok": True, "deleted": name}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    realm = ctx.realm_of("qc_engine")
    svc = QCEngineService(realm=realm)
    if config.get("attach_manager") and config.get("reconciler") is not None:
        svc.manager = QCPluginManager(
            root_ctx=ctx.root,
            reconciler=config["reconciler"],
            hmr=config.get("hmr"),
            qc_dir=Path(config["qc_dir"]),
            module_prefix=str(config.get("module_prefix") or "plugins.qc"),
        )
    ctx.set("qc_engine", svc)
