"""End-to-end Streamable HTTP MCP integration tests for /mcp."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, Tuple

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

fastmcp = pytest.importorskip("fastmcp")

from config import Settings
from server import create_app

_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _parse_mcp_body(resp: httpx.Response) -> Dict[str, Any]:
    ct = resp.headers.get("content-type", "")
    if "application/json" in ct:
        return resp.json()
    # Streamable HTTP SSE format: lines starting with "data: {...}"
    for line in resp.text.splitlines():
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload:
                return json.loads(payload)
    raise AssertionError(f"Could not parse MCP response (status={resp.status_code}): {resp.text!r}")


async def _mcp_init(ac: httpx.AsyncClient) -> str:
    r = await ac.post(
        "/mcp/",
        headers=_MCP_HEADERS,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest-mcp", "version": "1.0"},
            },
        },
    )
    assert r.status_code == 200, r.text
    sid = r.headers.get("mcp-session-id")
    assert sid, "Missing mcp-session-id header"
    # Send initialized notification
    await ac.post(
        "/mcp/",
        headers={**_MCP_HEADERS, "mcp-session-id": sid},
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    return sid


async def _mcp_rpc(
    ac: httpx.AsyncClient,
    sid: str,
    method: str,
    params: Dict[str, Any] | None = None,
    req_id: int = 2,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    r = await ac.post(
        "/mcp/",
        headers={**_MCP_HEADERS, "mcp-session-id": sid},
        json=body,
    )
    assert r.status_code == 200, r.text
    return _parse_mcp_body(r)


def _extract_tool_json(rpc_resp: Dict[str, Any]) -> Tuple[bool, Any]:
    result = rpc_resp.get("result") or {}
    is_err = bool(result.get("isError", False))
    structured = result.get("structuredContent")
    if structured is not None:
        return is_err, structured.get("result", structured)
    content = result.get("content") or []
    text = content[0].get("text", "") if content else ""
    try:
        return is_err, json.loads(text)
    except Exception:
        return is_err, text


def _make_mcp_app(tmp_path: Path, *, read_only: bool = False):
    qc_pkg_root = tmp_path / "mcp_qc_pkg"
    qc_dir = qc_pkg_root / "mcp_qc_gen"
    qc_dir.mkdir(parents=True)
    (qc_pkg_root / "__init__.py").write_text("", encoding="utf-8")
    (qc_dir / "__init__.py").write_text("", encoding="utf-8")
    sys.path.insert(0, str(qc_pkg_root))

    s = Settings()
    s.data_dir = tmp_path / "data"
    s.reaper_sec = 60
    app = create_app(
        s,
        enable_mcp=True,
        enable_spawn=False,
        enable_hmr=False,
        run_reaper_loop=False,
        mcp_read_only=read_only,
        qc_dir=qc_dir,
        qc_module_prefix="mcp_qc_gen",
    )
    return app, qc_pkg_root


def _cleanup_pkg(pkg_root: Path):
    if str(pkg_root) in sys.path:
        sys.path.remove(str(pkg_root))
    for m in list(sys.modules):
        if m == "mcp_qc_gen" or m.startswith("mcp_qc_gen."):
            sys.modules.pop(m, None)


def test_mcp_tools_lifecycle_qc_and_dynamic_toggle(tmp_path):
    async def _run():
        app, pkg_root = _make_mcp_app(tmp_path, read_only=False)
        try:
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as ac:
                    # 1. /health reports mcp_enabled = True
                    h = (await ac.get("/health")).json()
                    assert h["mcp_enabled"] is True

                    # 2. Initialize MCP session & list tools
                    sid = await _mcp_init(ac)
                    tools_resp = await _mcp_rpc(ac, sid, "tools/list", req_id=2)
                    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
                    expected = {
                        "list_connected_workers",
                        "list_task_types",
                        "submit_playblast",
                        "submit_job",
                        "list_recent_jobs",
                        "get_job_status",
                        "retry_failed_job",
                        "cancel_job",
                        "list_clients",
                        "list_qc_plugins",
                        "get_qc_plugin_status",
                        "propose_qc_plugin",
                        "dry_run_qc_plugin",
                        "run_qc_on_job",
                    }
                    assert expected.issubset(tool_names)
                    # Human approval gate: approve_qc_plugin must NOT be exposed to AI
                    assert "approve_qc_plugin" not in tool_names

                    # 3. Call submit_playblast -> get_job_status -> cancel_job
                    is_err, sub = _extract_tool_json(
                        await _mcp_rpc(
                            ac,
                            sid,
                            "tools/call",
                            {
                                "name": "submit_playblast",
                                "arguments": {
                                    "scene_path": "D:/ARK/sq010_sh020.ma",
                                    "seq": "sq010",
                                    "shot": "sh020",
                                    "project": "ARK",
                                },
                            },
                            req_id=3,
                        )
                    )
                    assert is_err is False
                    job_id = sub["job_id"]

                    is_err, st = _extract_tool_json(
                        await _mcp_rpc(ac, sid, "tools/call", {"name": "get_job_status", "arguments": {"job_id": job_id}}, req_id=4)
                    )
                    assert is_err is False and st["id"] == job_id

                    is_err, can = _extract_tool_json(
                        await _mcp_rpc(ac, sid, "tools/call", {"name": "cancel_job", "arguments": {"job_id": job_id}}, req_id=5)
                    )
                    assert is_err is False and can["ok"] is True

                    # 4. Call AI-QC MCP tools: propose -> dry_run -> inspect
                    sample_qc_src = (
                        "from plugins.providers.qc_engine import QCIssue, QCResult, QCRule\n"
                        "NAME = 'qc.mcp_ext_check'\n"
                        "INJECT = {'qc_engine': True}\n"
                        "def _chk(inp):\n"
                        "    ok = str(inp.get('scenefile') or '').endswith('.ma')\n"
                        "    return QCResult(rule='mcp_ext_check', passed=ok, issues=[] if ok else [QCIssue('EXT','error','Need .ma')])\n"
                        "def apply(ctx, cfg):\n"
                        "    ctx.on_dispose(ctx.qc_engine.register(QCRule(name='mcp_ext_check', target='server', check_server=_chk)))\n"
                    )
                    is_err, prop = _extract_tool_json(
                        await _mcp_rpc(
                            ac,
                            sid,
                            "tools/call",
                            {
                                "name": "propose_qc_plugin",
                                "arguments": {"name": "mcp_ext_check", "source_code": sample_qc_src},
                            },
                            req_id=6,
                        )
                    )
                    assert is_err is False and prop["ok"] is True
                    assert prop["plugin"]["stage"] == "staging"

                    is_err, dr = _extract_tool_json(
                        await _mcp_rpc(
                            ac,
                            sid,
                            "tools/call",
                            {
                                "name": "dry_run_qc_plugin",
                                "arguments": {"name": "mcp_ext_check", "sample_input": {"scenefile": "D:/shot.ma"}},
                            },
                            req_id=7,
                        )
                    )
                    assert is_err is False and dr["passed"] is True

                    # 5. Dynamically disable & re-enable feature.mcp_server via /plugins toggle!
                    r_off = await ac.post("/plugins/feature.mcp_server/toggle", json={"disabled": True})
                    assert r_off.status_code == 200
                    assert (await ac.get("/health")).json()["mcp_enabled"] is False
                    assert (await ac.post("/mcp/", headers=_MCP_HEADERS, json={})).status_code == 404

                    r_on = await ac.post("/plugins/feature.mcp_server/toggle", json={"disabled": False})
                    assert r_on.status_code == 200
                    assert (await ac.get("/health")).json()["mcp_enabled"] is True
                    sid2 = await _mcp_init(ac)
                    assert sid2
        finally:
            _cleanup_pkg(pkg_root)

    asyncio.run(_run())


def test_mcp_read_only_store_blocks_mutations(tmp_path):
    async def _run():
        app, pkg_root = _make_mcp_app(tmp_path, read_only=True)
        try:
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as ac:
                    sid = await _mcp_init(ac)

                    # Read tool succeeds
                    is_err, jobs = _extract_tool_json(
                        await _mcp_rpc(ac, sid, "tools/call", {"name": "list_recent_jobs", "arguments": {"limit": 5}}, req_id=2)
                    )
                    assert is_err is False and isinstance(jobs, list)

                    # Mutating tool is blocked by read_only_store interceptor
                    is_err, err_text = _extract_tool_json(
                        await _mcp_rpc(
                            ac,
                            sid,
                            "tools/call",
                            {"name": "submit_playblast", "arguments": {"scene_path": "D:/blocked.ma"}},
                            req_id=3,
                        )
                    )
                    assert is_err is True
                    assert "read_only_store" in str(err_text)
        finally:
            _cleanup_pkg(pkg_root)

    asyncio.run(_run())
