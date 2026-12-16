"""AI QC Plugin Generator provider — OpenAI-compatible LLM + offline template fallback."""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from core.context import Context
from plugins.providers.qc_engine import (
    QCValidationError,
    validate_qc_name,
    validate_qc_source,
)

logger = logging.getLogger("unified_server.plugins.qc_ai_generator")

NAME = "provider.qc_ai_generator"
PROVIDES = ("qc_ai_generator",)
INJECT: Dict[str, bool] = {}

DEFAULT_AI_BASE_URL = "http://127.0.0.1:38471/litellm/v1"
DEFAULT_SSO_LOGIN_PATH = "/__vts/login"
_PREFERRED_MODELS = (
    "deepseek-chat",
    "anthropic/claude-sonnet-latest",
    "anthropic/claude-5.5-sonnet",
    "claude-sonnet-latest",
    "chatgpt-4o",
    "gpt-4o",
)


class SSOAuthRequiredError(RuntimeError):
    """Raised when the local LiteLLM / OpenAI proxy requests SSO authentication."""

    def __init__(self, message: str, *, auth_url: Optional[str] = None):
        super().__init__(message)
        self.auth_url = auth_url


def _default_sso_url(base_url: str) -> Optional[str]:
    explicit = os.environ.get("QC_AI_SSO_URL", "").strip()
    if explicit:
        return explicit
    if not base_url:
        return None
    parsed = urlparse(base_url)
    if parsed.scheme and parsed.netloc and parsed.hostname in ("127.0.0.1", "localhost"):
        return f"{parsed.scheme}://{parsed.netloc}{DEFAULT_SSO_LOGIN_PATH}"
    return None


def _extract_auth_url(text: str, *, base_url: str = "") -> Optional[str]:
    m = re.search(r"https?://[^\s\"'<>]+", text or "")
    if m:
        return m.group(0)
    return _default_sso_url(base_url)

_SYSTEM_PROMPT = """You are a senior VFX/Animation Pipeline TD writing QC (Quality Control) rule plugins for a Studio Task Manager.

You MUST reply with a single JSON object (no surrounding prose) with keys:
{
  "name": "<snake_case_id matching ^[a-z][a-z0-9_]{1,48}$>",
  "target": "server" | "dcc",
  "app_name": "Maya" | null,
  "triggers": ["manual"] | ["playblast", "manual"],
  "description": "<1-sentence human summary>",
  "explanation": "<short explanation of what the QC rule checks>",
  "sample_input": { "scenefile": "...", "output": "...", "seq": "...", "shot": "..." },
  "source_code": "<complete Python module>"
}

STRICT RULES FOR source_code:
1. Must be valid Python 3.10+ and pass static AST validation:
   - NO imports of: subprocess, ctypes, socket, http, urllib, shutil, importlib, multiprocessing, signal, pty, webbrowser
   - NO calls to: eval, exec, __import__, compile, os.remove, os.unlink, os.system, os.popen, Path.unlink, open(..., 'w'/'a'/'x')
   - Read-only file inspection (os.path, pathlib, re, json, open(..., 'r')) IS allowed.
2. Module contract:
   - Define NAME = "qc.<name>"
   - Define INJECT = {"qc_engine": True}
   - Define apply(ctx, config) that calls ctx.on_dispose(ctx.qc_engine.register(QCRule(name="<name>", ...)))
   - IMPORTANT: QCRule(name="<name>", ...) MUST use the bare "<name>" WITHOUT the "qc." prefix!
   - Import QCIssue, QCResult, QCRule from plugins.providers.qc_engine
3. For target == "server":
   - Provide check_server(inp: dict) -> QCResult
   - Return QCResult(rule="<name>", passed=not any(i.severity == "error" for i in issues), issues=issues)
4. For target == "dcc":
   - Provide dcc_script (a pure-Python string defining `def check(cmds, ctx, payload):` returning `{"passed": bool, "issues": [{"code": str, "severity": "error"|"warning"|"info", "message": str, "target": str, "auto_fixable": bool}], "auto_fixed": int}`).
   - Inside dcc_script only use `cmds` (maya.cmds) and basic Python builtins (no imports needed).
   - For Maya camera 2D Pan/Zoom checks, inspect camera shapes (`cmds.ls(type='camera')`) for `panZoomEnabled`, `horizontalPan`, `verticalPan`, and `zoom` attributes (and `cmds.listRelatives(cam, parent=True)` if checking transform translation).
"""

_DCC_KEYWORDS = (
    "maya", "transform", "mesh", "poly", "node", "camera", "namespace",
    "history", "freeze", "frozen", "shader", "material", "joint", "rig",
    "keyframe", "fps", "scene graph", "outliner", "uv", "pivot", "pcube",
    "ngon", "unknown node", "layer",
)


def _slugify_name(text: str, prefix: str = "qc") -> str:
    words = re.findall(r"[a-zA-Z0-9]+", text.lower())
    stop = {
        "check", "qc", "please", "create", "generate", "make", "write", "rule",
        "plugin", "that", "for", "the", "a", "an", "to", "in", "of", "and",
        "with", "must", "should", "verify", "ensure", "all", "no", "not",
    }
    meaningful = [w for w in words if w not in stop][:4] or words[:3] or ["custom"]
    raw = "_".join([prefix] + meaningful)
    raw = re.sub(r"[^a-z0-9_]+", "_", raw).strip("_")
    if not raw or not raw[0].isalpha():
        raw = "qc_" + raw
    return raw[:48]


def _extract_json_block(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("LLM response must be a JSON object")
    return data


def _generate_offline_template(prompt: str, requested_target: str = "auto") -> Dict[str, Any]:
    """Deterministic AST-safe QC plugin generator for offline/no-API-key usage."""
    low = prompt.lower()
    if requested_target in ("server", "dcc"):
        target = requested_target
    else:
        target = "dcc" if any(k in low for k in _DCC_KEYWORDS) else "server"

    if target == "dcc":
        return _offline_dcc_plugin(prompt, low)
    return _offline_server_plugin(prompt, low)


def _offline_dcc_plugin(prompt: str, low: str) -> Dict[str, Any]:
    # 1. History / construction history check
    if "history" in low:
        name = _slugify_name("maya_no_history", "qc")
        dcc_script = (
            "def check(cmds, ctx, payload):\n"
            "    meshes = cmds.ls(type='mesh') or []\n"
            "    issues = []\n"
            "    fixed = 0\n"
            "    auto_fix = bool(payload.get('auto_fix', False))\n"
            "    for m in meshes:\n"
            "        hist = cmds.listHistory(m, pruneDagObjects=True) or []\n"
            "        non_mesh = [h for h in hist if h != m]\n"
            "        if non_mesh:\n"
            "            if auto_fix and hasattr(cmds, 'delete'):\n"
            "                cmds.delete(m, constructionHistory=True)\n"
            "                fixed += 1\n"
            "            else:\n"
            "                issues.append({\n"
            "                    'code': 'MAYA_HISTORY',\n"
            "                    'severity': 'error',\n"
            "                    'message': 'Mesh has construction history (' + str(len(non_mesh)) + ' nodes)',\n"
            "                    'target': m,\n"
            "                    'auto_fixable': True,\n"
            "                })\n"
            "    return {'passed': len(issues) == 0, 'issues': issues, 'auto_fixed': fixed}\n"
        )
        desc = "Ensure Maya meshes have no leftover construction history."
        expl = "Generated a Maya DCC QC plugin that inspects every mesh via `cmds.listHistory` and flags leftover construction history (supports `auto_fix`)."
    # 2. Namespace check
    elif "namespace" in low:
        name = _slugify_name("maya_namespaces", "qc")
        dcc_script = (
            "def check(cmds, ctx, payload):\n"
            "    nodes = cmds.ls(type='transform') or []\n"
            "    issues = []\n"
            "    for n in nodes:\n"
            "        if ':' in n:\n"
            "            issues.append({\n"
            "                'code': 'MAYA_NAMESPACE',\n"
            "                'severity': 'warning',\n"
            "                'message': 'Transform contains namespace: ' + n,\n"
            "                'target': n,\n"
            "                'auto_fixable': False,\n"
            "            })\n"
            "    return {'passed': len(issues) == 0, 'issues': issues, 'auto_fixed': 0}\n"
        )
        desc = "Check Maya transforms for unexpected namespaces."
        expl = "Generated a Maya DCC QC plugin that scans transform nodes for `:` namespaces."
    # 3. Unknown nodes check
    elif "unknown" in low:
        name = _slugify_name("maya_unknown_nodes", "qc")
        dcc_script = (
            "def check(cmds, ctx, payload):\n"
            "    unknowns = cmds.ls(type='unknown') or []\n"
            "    issues = [{\n"
            "        'code': 'MAYA_UNKNOWN_NODE',\n"
            "        'severity': 'error',\n"
            "        'message': 'Unknown node found: ' + u,\n"
            "        'target': u,\n"
            "        'auto_fixable': True,\n"
            "    } for u in unknowns]\n"
            "    return {'passed': len(issues) == 0, 'issues': issues, 'auto_fixed': 0}\n"
        )
        desc = "Verify the Maya scene contains no unknown nodes."
        expl = "Generated a Maya DCC QC plugin that checks `cmds.ls(type='unknown')` and fails if any unknown nodes exist."
    # 4. General Maya transform naming check (extracts quoted/mentioned tokens like pCube, bad_, tmp_)
    else:
        tokens = re.findall(r"['\"`]([a-zA-Z0-9_.\-]+)['\"`]", prompt)
        if not tokens:
            for candidate in ("pcube", "psphere", "bad_", "tmp_", "temp_", "test_", "unnamed"):
                if candidate in low:
                    tokens.append(candidate)
        if not tokens:
            tokens = ["pCube", "bad_"]
        name = _slugify_name(prompt, "qc_maya")
        tokens_repr = repr(tokens)
        dcc_script = (
            "def check(cmds, ctx, payload):\n"
            f"    forbidden = {tokens_repr}\n"
            "    nodes = cmds.ls(type='transform') or []\n"
            "    issues = []\n"
            "    for n in nodes:\n"
            "        nl = n.lower()\n"
            "        for tok in forbidden:\n"
            "            if tok.lower() in nl:\n"
            "                issues.append({\n"
            "                    'code': 'MAYA_FORBIDDEN_NAME',\n"
            "                    'severity': 'error',\n"
            "                    'message': 'Transform matches forbidden token ' + tok + ': ' + n,\n"
            "                    'target': n,\n"
            "                    'auto_fixable': False,\n"
            "                })\n"
            "                break\n"
            "    return {'passed': len(issues) == 0, 'issues': issues, 'auto_fixed': 0}\n"
        )
        desc = f"Check Maya transform nodes do not contain forbidden tokens: {', '.join(tokens)}."
        expl = f"Generated a Maya DCC QC plugin checking transform nodes against forbidden tokens {tokens}."

    source_code = (
        f'"""Auto-generated Maya DCC QC plugin: {desc}"""\n'
        "from __future__ import annotations\n\n"
        "from core.context import Context\n"
        "from plugins.providers.qc_engine import QCRule\n\n"
        f'NAME = "qc.{name}"\n'
        'INJECT = {"qc_engine": True}\n\n'
        f"DCC_SCRIPT = {dcc_script!r}\n\n"
        "def apply(ctx: Context, config: dict) -> None:\n"
        "    ctx.on_dispose(ctx.qc_engine.register(QCRule(\n"
        f'        name="{name}",\n'
        '        version="1.0.0",\n'
        '        target="dcc",\n'
        '        app_name="Maya",\n'
        '        triggers=["manual"],\n'
        f"        description={desc!r},\n"
        "        dcc_script=DCC_SCRIPT,\n"
        "    )))\n"
    )
    return {
        "name": name,
        "target": "dcc",
        "app_name": "Maya",
        "triggers": ["manual"],
        "description": desc,
        "explanation": expl,
        "sample_input": {"scenefile": "D:/projects/ARK/shots/sq010_sh020_anim_v0001.ma", "seq": "sq010", "shot": "sh020"},
        "source_code": source_code,
        "mode": "offline_fallback",
    }


def _offline_server_plugin(prompt: str, low: str) -> Dict[str, Any]:
    # 1. File size check (e.g. > 10KB, > 1MB)
    size_match = re.search(r"(\d+)\s*(kb|mb|bytes|b)\b", low)
    if "size" in low and size_match:
        qty = int(size_match.group(1))
        unit = size_match.group(2)
        mult = {"b": 1, "bytes": 1, "kb": 1024, "mb": 1024 * 1024}[unit]
        min_bytes = qty * mult
        name = _slugify_name(f"min_size_{qty}{unit}", "qc")
        desc = f"Verify output or scene file size is at least {qty}{unit.upper()}."
        expl = f"Generated a server-side QC plugin verifying the target file exists and is >= {min_bytes} bytes ({qty}{unit.upper()})."
        source_code = (
            f'"""Auto-generated server QC plugin: {desc}"""\n'
            "from __future__ import annotations\n\n"
            "import os\n"
            "from core.context import Context\n"
            "from plugins.providers.qc_engine import QCIssue, QCResult, QCRule\n\n"
            f'NAME = "qc.{name}"\n'
            'INJECT = {"qc_engine": True}\n'
            f"MIN_BYTES = {min_bytes}\n\n"
            "def _check(inp: dict) -> QCResult:\n"
            "    target = str(inp.get('output') or inp.get('scenefile') or '')\n"
            "    issues = []\n"
            "    if not target:\n"
            "        issues.append(QCIssue('MISSING_PATH', 'error', 'No file path provided', target=''))\n"
            "    elif not os.path.isfile(target):\n"
            "        issues.append(QCIssue('FILE_NOT_FOUND', 'error', f'File does not exist: {target}', target=target))\n"
            "    else:\n"
            "        sz = os.path.getsize(target)\n"
            "        if sz < MIN_BYTES:\n"
            "            issues.append(QCIssue('FILE_TOO_SMALL', 'error', f'File size {sz}B is smaller than minimum {MIN_BYTES}B', target=target))\n"
            f"    return QCResult(rule='{name}', passed=len(issues) == 0, issues=issues)\n\n"
            "def apply(ctx: Context, config: dict) -> None:\n"
            "    ctx.on_dispose(ctx.qc_engine.register(QCRule(\n"
            f'        name="{name}",\n'
            '        version="1.0.0",\n'
            '        target="server",\n'
            '        triggers=["playblast", "manual"],\n'
            f"        description={desc!r},\n"
            "        check_server=_check,\n"
            "    )))\n"
        )
        return {
            "name": name,
            "target": "server",
            "app_name": None,
            "triggers": ["playblast", "manual"],
            "description": desc,
            "explanation": expl,
            "sample_input": {"scenefile": "D:/projects/ARK/sq010_sh020.ma", "output": ""},
            "source_code": source_code,
            "mode": "offline_fallback",
        }

    # 2. Extension check (e.g. .ma, .mb, .fbx, .mp4)
    exts = re.findall(r"(\.(?:ma|mb|fbx|usd|usda|usdc|abc|mp4|mov|exr|png))\b", low)
    if ("ext" in low or "extension" in low or exts) and "naming" not in low and "convention" not in low:
        allowed = sorted(set(exts or [".ma"]))
        name = _slugify_name(prompt, "qc_ext")
        desc = f"Verify scene/output file extension is in {allowed}."
        expl = f"Generated a server-side QC plugin verifying that the file extension matches {allowed}."
        source_code = (
            f'"""Auto-generated server QC plugin: {desc}"""\n'
            "from __future__ import annotations\n\n"
            "import os\n"
            "from core.context import Context\n"
            "from plugins.providers.qc_engine import QCIssue, QCResult, QCRule\n\n"
            f'NAME = "qc.{name}"\n'
            'INJECT = {"qc_engine": True}\n'
            f"ALLOWED_EXTS = {allowed!r}\n\n"
            "def _check(inp: dict) -> QCResult:\n"
            "    target = str(inp.get('scenefile') or inp.get('output') or '')\n"
            "    issues = []\n"
            "    if not target:\n"
            "        issues.append(QCIssue('MISSING_PATH', 'error', 'No file path provided'))\n"
            "    else:\n"
            "        ext = os.path.splitext(target)[1].lower()\n"
            "        if ext not in ALLOWED_EXTS:\n"
            "            issues.append(QCIssue('INVALID_EXT', 'error', f'Extension {ext!r} not in {ALLOWED_EXTS}', target=target))\n"
            f"    return QCResult(rule='{name}', passed=len(issues) == 0, issues=issues)\n\n"
            "def apply(ctx: Context, config: dict) -> None:\n"
            "    ctx.on_dispose(ctx.qc_engine.register(QCRule(\n"
            f'        name="{name}",\n'
            '        version="1.0.0",\n'
            '        target="server",\n'
            '        triggers=["manual"],\n'
            f"        description={desc!r},\n"
            "        check_server=_check,\n"
            "    )))\n"
        )
        return {
            "name": name,
            "target": "server",
            "app_name": None,
            "triggers": ["manual"],
            "description": desc,
            "explanation": expl,
            "sample_input": {"scenefile": f"D:/projects/ARK/sq010_sh020{allowed[0]}"},
            "source_code": source_code,
            "mode": "offline_fallback",
        }

    # 3. Default server-side naming convention / regex / version check
    tokens = re.findall(r"['\"`]([a-zA-Z0-9_.\-]+)['\"`]", prompt)
    pattern = r"_v\d{3,4}" if ("version" in low or "v0" in low) else (
        r"(sq\d+|shot\d+|sh\d+)" if ("shot" in low or "sq" in low or "naming" in low or "convention" in low) else r"^[a-zA-Z0-9_.\-]+$"
    )
    name = _slugify_name(prompt, "qc_name")
    desc = f"Check scene filename follows studio naming rule ({tokens or pattern})."
    expl = (
        f"Generated a server-side filename naming QC plugin checking required tokens {tokens}"
        if tokens
        else f"Generated a server-side filename naming QC plugin matching regex `{pattern}` (no spaces allowed)."
    )
    source_code = (
        f'"""Auto-generated server QC plugin: {desc}"""\n'
        "from __future__ import annotations\n\n"
        "import os\n"
        "import re\n"
        "from core.context import Context\n"
        "from plugins.providers.qc_engine import QCIssue, QCResult, QCRule\n\n"
        f'NAME = "qc.{name}"\n'
        'INJECT = {"qc_engine": True}\n'
        f"REQUIRED_TOKENS = {tokens!r}\n"
        f"PATTERN = {pattern!r}\n\n"
        "def _check(inp: dict) -> QCResult:\n"
        "    target = str(inp.get('scenefile') or inp.get('output') or '')\n"
        "    fname = os.path.basename(target.replace('\\\\', '/'))\n"
        "    issues = []\n"
        "    if not fname:\n"
        "        issues.append(QCIssue('MISSING_FILENAME', 'error', 'No scene filename provided'))\n"
        "    else:\n"
        "        if ' ' in fname:\n"
        "            issues.append(QCIssue('SPACE_IN_NAME', 'error', f'Filename must not contain spaces: {fname}', target=target))\n"
        "        for tok in REQUIRED_TOKENS:\n"
        "            if tok not in fname:\n"
        "                issues.append(QCIssue('MISSING_TOKEN', 'error', f'Filename missing required token {tok!r}: {fname}', target=target))\n"
        "        if not REQUIRED_TOKENS and not re.search(PATTERN, fname, re.IGNORECASE):\n"
        "            issues.append(QCIssue('NAMING_MISMATCH', 'error', f'Filename {fname!r} does not match pattern {PATTERN!r}', target=target))\n"
        f"    return QCResult(rule='{name}', passed=len(issues) == 0, issues=issues)\n\n"
        "def apply(ctx: Context, config: dict) -> None:\n"
        "    ctx.on_dispose(ctx.qc_engine.register(QCRule(\n"
        f'        name="{name}",\n'
        '        version="1.0.0",\n'
        '        target="server",\n'
        '        triggers=["manual"],\n'
        f"        description={desc!r},\n"
        "        check_server=_check,\n"
        "    )))\n"
    )
    sample_name = f"sq010_sh020_{tokens[0]}_v0001.ma" if tokens else "sq010_sh020_anim_v0001.ma"
    return {
        "name": name,
        "target": "server",
        "app_name": None,
        "triggers": ["manual"],
        "description": desc,
        "explanation": expl,
        "sample_input": {"scenefile": f"D:/projects/ARK/shots/{sample_name}", "seq": "sq010", "shot": "sh020"},
        "source_code": source_code,
        "mode": "offline_fallback",
    }


class QCAIGeneratorService:
    """Generates AST-verified QC plugins via an OpenAI-compatible API (default: local LiteLLM SSO) or offline fallback."""

    def __init__(
        self,
        *,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        timeout_sec: Optional[float] = None,
    ):
        self.base_url = (
            base_url or os.environ.get("QC_AI_BASE_URL", DEFAULT_AI_BASE_URL)
        ).strip()
        self.api_key = (api_key or os.environ.get("QC_AI_API_KEY", "")).strip()
        self.model = (model or os.environ.get("QC_AI_MODEL", "")).strip()
        env_timeout = os.environ.get("QC_AI_TIMEOUT_SEC", "")
        self.timeout_sec = float(timeout_sec if timeout_sec is not None else (env_timeout or 180.0))
        self._cached_default_model: Optional[str] = None

    def _is_local_proxy(self, url: str) -> bool:
        low = (url or "").lower()
        return "127.0.0.1" in low or "localhost" in low

    def status(self) -> Dict[str, Any]:
        configured = bool(self.base_url and (self.api_key or self._is_local_proxy(self.base_url)))
        return {
            "configured": configured,
            "mode": "llm" if configured else "offline_fallback",
            "base_url": self.base_url,
            "model": self.model or self._cached_default_model or "",
            "sso_proxy": self._is_local_proxy(self.base_url),
            "sso_url": _default_sso_url(self.base_url),
        }

    def _pick_default_model(self, model_ids: List[str]) -> str:
        if self.model and self.model in model_ids:
            return self.model
        for pref in _PREFERRED_MODELS:
            if pref in model_ids:
                return pref
        return model_ids[0] if model_ids else (self.model or "deepseek-chat")

    async def list_models(
        self,
        *,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Discover chat models via OpenAI-compatible GET {base_url}/models."""
        eff_url = (base_url or self.base_url or DEFAULT_AI_BASE_URL).strip().rstrip("/")
        eff_key = (api_key if api_key is not None else self.api_key).strip()
        endpoint = eff_url if eff_url.endswith("/models") else f"{eff_url}/models"

        headers: Dict[str, str] = {}
        if eff_key:
            headers["Authorization"] = f"Bearer {eff_key}"

        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(endpoint, headers=headers)
                if resp.status_code in (401, 403):
                    auth_url = _extract_auth_url(resp.text, base_url=eff_url)
                    return {
                        "ok": False,
                        "sso_required": True,
                        "auth_url": auth_url,
                        "base_url": eff_url,
                        "models": [],
                        "default_model": self.model or "",
                        "error": f"SSO authentication required (HTTP {resp.status_code})",
                    }
                resp.raise_for_status()
                payload = resp.json()
        except Exception as exc:
            return {
                "ok": False,
                "sso_required": False,
                "auth_url": None,
                "base_url": eff_url,
                "models": [],
                "default_model": self.model or "",
                "error": str(exc),
            }

        raw_models = payload.get("data") if isinstance(payload, dict) else []
        chat_ids: List[str] = []
        for item in raw_models or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            mode = item.get("mode")
            if mode is None or mode == "chat":
                chat_ids.append(str(item["id"]))
        chat_ids = sorted(set(chat_ids))
        default_model = self._pick_default_model(chat_ids)
        self._cached_default_model = default_model

        return {
            "ok": True,
            "sso_required": False,
            "auth_url": _default_sso_url(eff_url),
            "base_url": eff_url,
            "models": chat_ids,
            "default_model": default_model,
            "error": None,
        }

    async def _call_llm(
        self,
        messages: List[Dict[str, str]],
        *,
        base_url: str,
        api_key: str,
        model: str,
    ) -> str:
        endpoint = base_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload = {
            "model": model or "deepseek-chat",
            "messages": messages,
            "temperature": 0.2,
        }
        timeout = httpx.Timeout(
            connect=10.0,
            read=self.timeout_sec,
            write=30.0,
            pool=10.0,
        )
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(endpoint, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise RuntimeError(
                f"AI gateway timed out after {int(self.timeout_sec)}s waiting for model '{model}' at {endpoint}. "
                "If an SSO sign-in prompt appeared, complete login and retry (or switch to a faster model)."
            ) from exc
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Could not reach AI gateway at {endpoint}: {type(exc).__name__}: {exc}"
            ) from exc

        if resp.status_code in (401, 403):
            auth_url = _extract_auth_url(resp.text, base_url=base_url)
            raise SSOAuthRequiredError(
                f"SSO sign-in required by AI gateway (HTTP {resp.status_code}). "
                "Please authenticate via SSO and retry.",
                auth_url=auth_url,
            )
        if resp.status_code >= 400:
            snippet = (resp.text or "")[:300].strip()
            raise RuntimeError(
                f"AI gateway returned HTTP {resp.status_code} for model '{model}': {snippet or resp.reason_phrase}"
            )
        data = resp.json()
        return str(data["choices"][0]["message"]["content"])

    async def generate(
        self,
        prompt: str,
        *,
        target: str = "auto",
        history: Optional[List[Dict[str, str]]] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        force_offline: bool = False,
        existing_rule_name: Optional[str] = None,
        existing_source: Optional[str] = None,
        feedback_context: Optional[str] = None,
    ) -> Dict[str, Any]:
        eff_url = (base_url or self.base_url).strip()
        eff_key = (api_key or self.api_key).strip()
        eff_model = (model or self.model or self._cached_default_model or "").strip()
        use_llm = (
            not force_offline
            and bool(eff_url)
            and bool(eff_key or self._is_local_proxy(eff_url))
        )

        if not use_llm:
            result = _generate_offline_template(prompt, requested_target=target)
            if existing_rule_name:
                old_name = result["name"]
                result["name"] = existing_rule_name
                result["source_code"] = result["source_code"].replace(old_name, existing_rule_name)
            validate_qc_name(result["name"])
            validate_qc_source(result["source_code"])
            return result

        if not eff_model:
            discovered = await self.list_models(base_url=eff_url, api_key=eff_key)
            if discovered.get("sso_required"):
                raise SSOAuthRequiredError(
                    discovered.get("error") or "SSO authentication required",
                    auth_url=discovered.get("auth_url"),
                )
            if not discovered.get("ok"):
                raise RuntimeError(
                    f"AI gateway at {eff_url} is unreachable or returned an error: "
                    f"{discovered.get('error') or 'no models returned'}"
                )
            eff_model = discovered.get("default_model") or "deepseek-chat"

        messages: List[Dict[str, str]] = [{"role": "system", "content": _SYSTEM_PROMPT}]
        for item in (history or [])[-8:]:
            role = item.get("role")
            content = item.get("content")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": str(content)})

        user_parts: List[str] = []
        if existing_rule_name and existing_source:
            user_parts.append(
                f"You are IMPROVING an EXISTING QC plugin named `{existing_rule_name}`.\n"
                f"You MUST keep `\"name\": \"{existing_rule_name}\"`, `NAME = \"qc.{existing_rule_name}\"`, "
                f"and `QCRule(name=\"{existing_rule_name}\", ...)`.\n\n"
                f"Current source code of `plugins/qc/{existing_rule_name}.py`:\n"
                f"```python\n{existing_source}\n```"
            )
            if feedback_context:
                user_parts.append(f"\nLatest test/error context:\n{feedback_context}")
            user_parts.append(f"\nUser improvement request:\n{prompt}")
        else:
            if target in ("server", "dcc"):
                user_parts.append(f"[Target preference: {target}]")
            user_parts.append(prompt)

        messages.append({"role": "user", "content": "\n".join(user_parts)})

        last_err: Optional[str] = None
        for attempt in range(2):
            raw = await self._call_llm(
                messages,
                base_url=eff_url,
                api_key=eff_key,
                model=eff_model,
            )
            try:
                parsed = _extract_json_block(raw)
                if existing_rule_name:
                    name = validate_qc_name(existing_rule_name)
                else:
                    raw_name = str(parsed.get("name") or _slugify_name(prompt))
                    try:
                        name = validate_qc_name(raw_name)
                    except QCValidationError:
                        name = validate_qc_name(_slugify_name(raw_name))
                source_code = str(parsed.get("source_code") or "")
                validate_qc_source(source_code)
                return {
                    "name": name,
                    "target": parsed.get("target") if parsed.get("target") in ("server", "dcc") else "server",
                    "app_name": parsed.get("app_name"),
                    "triggers": list(parsed.get("triggers") or ["manual"]),
                    "description": str(parsed.get("description") or ""),
                    "explanation": str(parsed.get("explanation") or parsed.get("description") or "Generated QC rule."),
                    "sample_input": dict(parsed.get("sample_input") or {"scenefile": "D:/projects/ARK/sq010_sh020.ma"}),
                    "source_code": source_code,
                    "mode": "llm",
                    "model": eff_model,
                    "edited": bool(existing_rule_name),
                }
            except (ValueError, KeyError, QCValidationError) as exc:
                last_err = str(exc)
                logger.warning("AI QC generation attempt %d failed validation: %s", attempt + 1, last_err)
                messages.append({"role": "assistant", "content": raw})
                messages.append({
                    "role": "user",
                    "content": (
                        f"Your previous output failed validation: {last_err}. "
                        "Fix the JSON/Python source_code strictly following the AST safety rules and return ONLY valid JSON."
                    ),
                })

        raise QCValidationError(f"AI failed to generate a valid QC plugin after self-repair: {last_err}")


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    svc = QCAIGeneratorService(
        base_url=str(config.get("base_url") or ""),
        api_key=str(config.get("api_key") or ""),
        model=str(config.get("model") or ""),
    )
    ctx.set("qc_ai_generator", svc)
