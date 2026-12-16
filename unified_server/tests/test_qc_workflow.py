"""AI-Driven QC Plugin workflow tests: staging realm, interceptors, AST guard, approval & DCC handler."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings
from handlers import qc_validate
from server import create_app

_VALID_SERVER_QC = """
from plugins.providers.qc_engine import QCIssue, QCResult, QCRule

NAME = "qc.naming_check"
INJECT = {"qc_engine": True, "store": True, "spawner": False}

def _check(inp):
    scene = str(inp.get("scenefile") or "")
    issues = []
    if not scene.endswith(".ma"):
        issues.append(QCIssue("BAD_EXT", "error", "Scene must be .ma", target=scene))
    return QCResult(rule="naming_check", passed=len(issues) == 0, issues=issues)

def apply(ctx, config):
    # Verify read-only store works for reads during apply
    _ = ctx.store.list_jobs(limit=1)
    ctx.on_dispose(ctx.qc_engine.register(QCRule(
        name="naming_check",
        target="server",
        triggers=["manual"],
        description="Checks scene ends with .ma",
        check_server=_check,
    )))
"""

_MUTATING_STORE_QC = """
from plugins.providers.qc_engine import QCRule, QCResult

NAME = "qc.bad_mutator"
INJECT = {"qc_engine": True, "store": True}

def apply(ctx, config):
    # Attempt to mutate production/staging store -> MUST raise PermissionError via read_only_store!
    ctx.store.create_job("playblast", "hack", "p", "u", {}, [])
"""

_VALID_DCC_QC = """
from plugins.providers.qc_engine import QCRule

NAME = "qc.maya_node_check"
INJECT = {"qc_engine": True}

DCC_SCRIPT = '''
def check(cmds, ctx, payload):
    nodes = cmds.ls(type="transform") or []
    bad = [n for n in nodes if "bad_" in n]
    issues = [{"code": "BAD_NAME", "severity": "error", "message": "Bad node " + n, "target": n, "auto_fixable": False} for n in bad]
    return {"passed": len(issues) == 0, "issues": issues, "auto_fixed": 0}
'''

def apply(ctx, config):
    ctx.on_dispose(ctx.qc_engine.register(QCRule(
        name="maya_node_check",
        target="dcc",
        app_name="Maya",
        triggers=["manual"],
        description="Checks Maya transform naming",
        dcc_script=DCC_SCRIPT,
    )))
"""


def _make_isolated_qc_app(tmp_path: Path):
    # Create an isolated temporary Python package for generated QC plugins so tests never pollute repo
    qc_pkg_root = tmp_path / "test_qc_pkg"
    qc_dir = qc_pkg_root / "qc_gen"
    qc_dir.mkdir(parents=True)
    (qc_pkg_root / "__init__.py").write_text("", encoding="utf-8")
    (qc_dir / "__init__.py").write_text("", encoding="utf-8")

    s = Settings()
    s.data_dir = tmp_path / "data"
    s.reaper_sec = 60

    sys.path.insert(0, str(qc_pkg_root))
    app = create_app(
        s,
        enable_mcp=False,
        enable_spawn=True,  # enabled so we can verify noop_spawner interceptor in staging
        enable_hmr=False,
        run_reaper_loop=False,
        qc_dir=qc_dir,
        qc_module_prefix="qc_gen",
    )
    return app, qc_dir, qc_pkg_root


def _cleanup_sys(qc_pkg_root: Path):
    if str(qc_pkg_root) in sys.path:
        sys.path.remove(str(qc_pkg_root))
    for m in list(sys.modules):
        if m == "qc_gen" or m.startswith("qc_gen."):
            sys.modules.pop(m, None)


def test_qc_ast_guard_rejects_unsafe_code(tmp_path):
    app, _qc_dir, pkg_root = _make_isolated_qc_app(tmp_path)
    try:
        with TestClient(app) as client:
            for bad_src in (
                "import subprocess\ndef apply(ctx, cfg): pass\n",
                "def apply(ctx, cfg): eval('1+1')\n",
                "import os\ndef apply(ctx, cfg): os.remove('x')\n",
                "def apply(ctx, cfg): open('x.txt', 'w')\n",
            ):
                r = client.post(
                    "/qc/plugins/propose",
                    json={"name": "unsafe_rule", "source_code": bad_src},
                )
                assert r.status_code == 400
    finally:
        _cleanup_sys(pkg_root)


def test_qc_staging_isolation_dry_run_stale_hash_and_approval(tmp_path):
    app, qc_dir, pkg_root = _make_isolated_qc_app(tmp_path)
    try:
        with TestClient(app) as client:
            # 1. Staging interceptor blocks store mutation
            r_mut = client.post(
                "/qc/plugins/propose",
                json={"name": "bad_mutator", "source_code": _MUTATING_STORE_QC},
            )
            assert r_mut.status_code == 200
            assert r_mut.json()["ok"] is False
            assert "PermissionError" in (r_mut.json()["plugin"]["last_error"] or "")

            # 2. Propose valid server-side QC plugin -> loads ONLY in qc_staging realm
            r = client.post(
                "/qc/plugins/propose",
                json={"name": "naming_check", "source_code": _VALID_SERVER_QC},
            )
            assert r.status_code == 200
            body = r.json()
            assert body["ok"] is True
            assert body["plugin"]["stage"] == "staging"
            assert body["plugin"]["isolate"]["qc_engine"] == "qc_staging"
            assert "read_only_store" in body["plugin"]["intercept"]
            assert "noop_spawner" in body["plugin"]["intercept"]

            # Production qc_engine MUST NOT see naming_check yet
            run_before = client.post(
                "/qc/run",
                json={"scenefile": "D:/bad.fbx", "rule_names": ["naming_check"]},
            ).json()
            assert run_before["server_report"]["rules_run"] == []

            # Approve without dry_run -> 400
            assert client.post("/qc/plugins/naming_check/approve", json={"approved_by": "lead"}).status_code == 400

            # 3. Run dry_run -> passes
            dr = client.post(
                "/qc/plugins/naming_check/dry_run",
                json={"sample_input": {"scenefile": "D:/shot010.ma"}},
            )
            assert dr.status_code == 200
            assert dr.json()["passed"] is True

            # 4. Mutate file on disk after dry_run -> approve MUST return 409 Conflict
            pfile = qc_dir / "naming_check.py"
            pfile.write_text(_VALID_SERVER_QC + "\n# edited after dry run\n", encoding="utf-8")
            r_stale = client.post("/qc/plugins/naming_check/approve", json={"approved_by": "lead"})
            assert r_stale.status_code == 409

            # 5. Re-run dry_run -> approve succeeds -> production qc_engine now runs it!
            dr2 = client.post(
                "/qc/plugins/naming_check/dry_run",
                json={"sample_input": {"scenefile": "D:/shot010.ma"}},
            )
            assert dr2.status_code == 200 and dr2.json()["passed"] is True

            r_ok = client.post("/qc/plugins/naming_check/approve", json={"approved_by": "lead"})
            assert r_ok.status_code == 200
            assert r_ok.json()["plugin"]["stage"] == "production"
            assert r_ok.json()["plugin"]["isolate"] == {}

            run_after = client.post(
                "/qc/run",
                json={"scenefile": "D:/bad.fbx", "rule_names": ["naming_check"]},
            ).json()
            assert run_after["server_report"]["rules_run"] == ["naming_check"]
            assert run_after["server_report"]["passed"] is False
            assert run_after["server_report"]["issues"][0]["code"] == "BAD_EXT"
    finally:
        _cleanup_sys(pkg_root)


def test_qc_dcc_dispatch_and_handler_sha256_verification(tmp_path):
    app, _qc_dir, pkg_root = _make_isolated_qc_app(tmp_path)
    try:
        with TestClient(app) as client:
            assert client.post(
                "/qc/plugins/propose",
                json={"name": "maya_node_check", "source_code": _VALID_DCC_QC},
            ).json()["ok"] is True

            assert client.post(
                "/qc/plugins/maya_node_check/dry_run",
                json={"sample_input": {"scenefile": "D:/sh010.ma"}},
            ).json()["passed"] is True

            assert client.post(
                "/qc/plugins/maya_node_check/approve",
                json={"approved_by": "lead"},
            ).status_code == 200

            # Dispatch DCC QC job via /qc/run
            run_resp = client.post(
                "/qc/run",
                json={
                    "scenefile": "D:/sh010.ma",
                    "seq": "sq010",
                    "shot": "sh010",
                    "rule_names": ["maya_node_check"],
                    "include_dcc": True,
                },
            ).json()
            dcc_job_id = run_resp["dcc_job_id"]
            assert dcc_job_id is not None

            job = client.get(f"/jobs/{dcc_job_id}").json()
            payload = job["tasks"][0]["payload"]
            assert len(payload["checks"]) == 1

            # Execute handlers/qc_validate.py directly with a mock Maya cmds object
            opened_files = []
            mock_cmds = SimpleNamespace(
                file=lambda *a, **kw: (
                    True if kw.get("q") else (opened_files.append(a[0]) if kw.get("open") else None)
                ),
                ls=lambda **_kw: ["pCube1", "bad_rig_grp"],
            )
            res = qc_validate.run(payload, ctx=None, cmds=mock_cmds)
            assert opened_files == ["D:/sh010.ma"]
            assert res["qc"] is False
            assert res["issues"][0]["code"] == "BAD_NAME"
            assert res["issues"][0]["target"] == "bad_rig_grp"

            # Tamper with script -> SHA-256 verification refuses execution
            payload["checks"][0]["script"] += "\n# tampered\n"
            res_tampered = qc_validate.run(payload, ctx=None, cmds=mock_cmds)
            assert res_tampered["qc"] is False
            assert res_tampered["issues"][0]["code"] == "QC_HASH_MISMATCH"
    finally:
        _cleanup_sys(pkg_root)


def test_ai_qc_chat_auto_gen_and_unified_qc_job_logs(tmp_path):
    """End-to-end: AI chat generates server + DCC QC rules -> approve -> POST /jobs qc_validate runs ALL & returns PASS/FAIL logs."""
    app, _qc_dir, pkg_root = _make_isolated_qc_app(tmp_path)
    try:
        with TestClient(app) as client:
            # 1. Check AI status endpoint
            st = client.get("/qc/ai/status")
            assert st.status_code == 200
            assert "mode" in st.json()

            # 2. Generate & stage a server-side QC plugin via AI chat (offline fallback)
            chat_srv = client.post(
                "/qc/ai/chat",
                json={
                    "message": "Check scene file extension must be .ma",
                    "target": "server",
                    "force_offline": True,
                },
            )
            assert chat_srv.status_code == 200
            srv_body = chat_srv.json()
            assert srv_body["ok"] is True
            srv_name = srv_body["generated"]["name"]
            assert srv_body["generated"]["target"] == "server"
            assert srv_body["proposal"]["ok"] is True
            assert srv_body["dry_run"]["passed"] is True

            # Approve server-side QC rule to production
            assert client.post(
                f"/qc/plugins/{srv_name}/approve",
                json={"approved_by": "lead"},
            ).status_code == 200

            # 3. Submit a server-only qc_validate job -> runs ALL approved server rules immediately!
            #    Note: playblast_output_qc (built-in) will FAIL (no output mp4) while srv_name (.ma) will PASS!
            job_resp = client.post(
                "/jobs",
                json={
                    "kind": "qc_validate",
                    "title": "QC Scene Only",
                    "project": "ARK",
                    "user": "artist",
                    "tasks": [{
                        "type": "qc_validate",
                        "app_name": "Maya",
                        "payload": {"scenefile": "D:/projects/ARK/sq010_sh020.ma", "seq": "sq010", "shot": "sh020"},
                    }],
                },
            )
            assert job_resp.status_code == 200
            job_id_1 = job_resp.json()["job_id"]

            # Server-only QC job completes immediately with structured PASS/FAIL logs
            qc_log_1 = client.get(f"/jobs/{job_id_1}/qc_log").json()
            assert qc_log_1["total_count"] >= 2
            by_rule_1 = {item["rule"]: item for item in qc_log_1["results"]}
            assert by_rule_1[srv_name]["passed"] is True
            assert by_rule_1["playblast_output_qc"]["passed"] is False
            assert "[PASS]" in qc_log_1["log_text"]
            assert "[FAIL]" in qc_log_1["log_text"]

            # Narrowed rule_names checkbox selection runs ONLY the selected rule
            job_sub = client.post(
                "/jobs",
                json={
                    "kind": "qc_validate",
                    "title": "QC Subset",
                    "project": "ARK",
                    "user": "artist",
                    "tasks": [{
                        "type": "qc_validate",
                        "app_name": "Maya",
                        "payload": {
                            "scenefile": "D:/projects/ARK/sq010_sh020.ma",
                            "rule_names": [srv_name],
                        },
                    }],
                },
            ).json()["job_id"]
            qc_log_sub = client.get(f"/jobs/{job_sub}/qc_log").json()
            assert qc_log_sub["rules_run"] == [srv_name]
            assert qc_log_sub["passed"] is True
            assert qc_log_sub["passed_count"] == 1
            assert qc_log_sub["failed_count"] == 0

            # 4. Now generate & approve a Maya DCC QC rule via AI chat
            chat_dcc = client.post(
                "/qc/ai/chat",
                json={
                    "message": "Maya check: no transform nodes named pCube or bad_",
                    "target": "dcc",
                    "force_offline": True,
                },
            )
            assert chat_dcc.status_code == 200
            dcc_body = chat_dcc.json()
            dcc_name = dcc_body["generated"]["name"]
            assert dcc_body["generated"]["target"] == "dcc"
            assert dcc_body["dry_run"]["passed"] is True
            assert client.post(
                f"/qc/plugins/{dcc_name}/approve",
                json={"approved_by": "lead"},
            ).status_code == 200

            # 5. Submit hybrid qc_validate job -> auto-attaches DCC checks + merges server & DCC results!
            job_id_2 = client.post(
                "/jobs",
                json={
                    "kind": "qc_validate",
                    "title": "QC Hybrid All Items",
                    "project": "ARK",
                    "user": "artist",
                    "tasks": [{
                        "type": "qc_validate",
                        "app_name": "Maya",
                        "payload": {"scenefile": "D:/projects/ARK/sq010_sh020.ma", "seq": "sq010", "shot": "sh020"},
                    }],
                },
            ).json()["job_id"]

            # Worker claims the task (auto-populated with approved DCC checks)
            claim = client.post("/tasks/claim", json={"pid": 11111, "app_name": "Maya"})
            assert claim.status_code == 200
            claimed_task = claim.json()
            assert any(c["name"] == dcc_name for c in claimed_task["payload"]["checks"])

            # Run handlers/qc_validate.py with a mock Maya scene containing "pCube1"
            mock_cmds = SimpleNamespace(
                file=lambda *a, **kw: True if kw.get("q") else None,
                ls=lambda **_kw: ["cam_main", "pCube1"],
            )
            worker_res = qc_validate.run(claimed_task["payload"], ctx=None, cmds=mock_cmds)
            comp = client.post(
                f"/tasks/{claimed_task['id']}/complete",
                json={"ok": True, "result": worker_res},
            )
            assert comp.status_code == 200

            # Unified QC log now merges BOTH server-side and Maya DCC-side PASS/FAIL items!
            qc_log_2 = client.get(f"/jobs/{job_id_2}/qc_log").json()
            by_rule_2 = {item["rule"]: item for item in qc_log_2["results"]}
            assert by_rule_2[srv_name]["passed"] is True
            assert by_rule_2[srv_name]["target"] == "server"
            assert by_rule_2[dcc_name]["passed"] is False
            assert by_rule_2[dcc_name]["target"] == "dcc"
            assert by_rule_2[dcc_name]["issues"][0]["target"] == "pCube1"
            assert f"[PASS] {srv_name} (server)" in qc_log_2["log_text"]
            assert f"[FAIL] {dcc_name} (dcc)" in qc_log_2["log_text"]
    finally:
        _cleanup_sys(pkg_root)


def test_litellm_default_gateway_models_sso_and_separate_window(tmp_path):
    """Verify default http://127.0.0.1:38471/litellm/v1 config, SSO 401 handling, and /app/qc-studio.html."""
    from plugins.providers.qc_ai_generator import DEFAULT_AI_BASE_URL, QCAIGeneratorService, SSOAuthRequiredError

    svc = QCAIGeneratorService()
    assert svc.base_url == DEFAULT_AI_BASE_URL == "http://127.0.0.1:38471/litellm/v1"
    assert svc.status()["sso_proxy"] is True
    assert svc.status()["sso_url"] == "http://127.0.0.1:38471/__vts/login"

    app, _qc_dir, pkg_root = _make_isolated_qc_app(tmp_path)
    try:
        with TestClient(app) as client:
            # Separate AI QC Studio window files are served under /app/
            assert client.get("/app/qc-studio.html").status_code == 200
            assert client.get("/app/qc-studio.js").status_code == 200
            assert "AI QC Studio" in client.get("/app/qc-studio.html").text

            # /qc/ai/models returns normalized schema (either live local LiteLLM or clean error)
            r_models = client.get("/qc/ai/models")
            assert r_models.status_code == 200
            mbody = r_models.json()
            assert "models" in mbody and "sso_required" in mbody and "default_model" in mbody

            # Simulate an SSO 401 challenge from the AI gateway -> /qc/ai/chat returns 401 with sso_required
            gen_svc = app.state.root_ctx.get("qc_ai_generator")
            orig_generate = gen_svc.generate

            async def _fake_sso_challenge(*_a, **_kw):
                raise SSOAuthRequiredError("SSO required", auth_url="http://127.0.0.1:38471/sso/login")

            gen_svc.generate = _fake_sso_challenge
            try:
                r_sso = client.post("/qc/ai/chat", json={"message": "check naming"})
                assert r_sso.status_code == 401
                detail = r_sso.json()["detail"]
                assert detail["sso_required"] is True
                assert detail["auth_url"] == "http://127.0.0.1:38471/sso/login"
            finally:
                gen_svc.generate = orig_generate
    finally:
        _cleanup_sys(pkg_root)


def test_qc_prefix_normalization_mock_dcc_dry_run_and_test_scene(tmp_path):
    """Plugins registering QCRule(name='qc.<id>') normalize cleanly, run mock-cmds dry_run, and support /test_scene."""
    prefixed_dcc_src = """
NAME = "qc.cam_pan_zoom"
INJECT = {"qc_engine": True}

dcc_script = '''
def check(cmds, ctx, payload):
    issues = []
    for cam in cmds.ls(type='camera'):
        if cmds.objExists(cam + '.focalLength') and cmds.keyframe(cam + '.focalLength', query=True, keyframeCount=True) > 0:
            issues.append({"code": "ZOOM_KEY", "severity": "error", "message": "Zoom key on " + cam, "target": cam, "auto_fixable": False})
    return {"passed": len(issues) == 0, "issues": issues, "auto_fixed": 0}
'''

def apply(ctx, config):
    from plugins.providers.qc_engine import QCRule
    ctx.on_dispose(ctx.qc_engine.register(QCRule(
        name=NAME,  # intentionally has "qc." prefix like LLM output
        target="dcc",
        triggers=["playblast", "manual"],
        dcc_script=dcc_script,
    )))
"""
    app, _qc_dir, pkg_root = _make_isolated_qc_app(tmp_path)
    try:
        with TestClient(app) as client:
            r = client.post(
                "/qc/plugins/propose",
                json={"name": "cam_pan_zoom", "source_code": prefixed_dcc_src},
            )
            assert r.status_code == 200
            body = r.json()
            assert body["ok"] is True
            assert body["plugin"]["rule"] is not None
            assert body["plugin"]["rule"]["name"] == "cam_pan_zoom"

            # Mock-cmds dry_run passes on clean default mock scene
            dr_ok = client.post(
                "/qc/plugins/cam_pan_zoom/dry_run",
                json={"sample_input": {"scenefile": "D:/sh010.ma"}},
            )
            assert dr_ok.status_code == 200 and dr_ok.json()["passed"] is True

            # Mock-cmds dry_run catches animated focalLength when mock_scene injects keyframes
            dr_fail = client.post(
                "/qc/plugins/cam_pan_zoom/dry_run",
                json={
                    "sample_input": {
                        "scenefile": "D:/sh010.ma",
                        "mock_scene": {"keyframes": {"cam_mainShape.focalLength": 5}},
                    }
                },
            )
            assert dr_fail.status_code == 200 and dr_fail.json()["passed"] is False
            assert dr_fail.json()["result"]["issues"][0]["code"] == "ZOOM_KEY"

            # /test_scene works even while still in staging, dispatching a real Maya qc_validate test job
            ts = client.post(
                "/qc/plugins/cam_pan_zoom/test_scene",
                json={"scenefile": '"D:\\proj\\shot010.ma"'},
            )
            assert ts.status_code == 200
            ts_body = ts.json()
            assert ts_body["target"] == "dcc"
            assert ts_body["stage"] == "staging"
            assert ts_body["job_id"] is not None
            job = client.get(f"/jobs/{ts_body['job_id']}").json()
            assert job["tasks"][0]["payload"]["scenefile"] == "D:/proj/shot010.ma"
            assert job["tasks"][0]["payload"]["checks"][0]["name"] == "cam_pan_zoom"
    finally:
        _cleanup_sys(pkg_root)


def test_iterative_qc_refinement_and_delete(tmp_path):
    """Chat with editing_rule feeds existing source + test context to LLM, updates same rule in place, and DELETE cleans up."""
    import json as _json

    app, qc_dir, pkg_root = _make_isolated_qc_app(tmp_path)
    try:
        with TestClient(app) as client:
            # 1. Propose v1 rule
            v1_src = _VALID_SERVER_QC
            r1 = client.post(
                "/qc/plugins/propose",
                json={"name": "naming_check", "source_code": v1_src},
            )
            assert r1.status_code == 200 and r1.json()["ok"] is True

            # 2. Mock _call_llm to verify existing source is sent in prompt and return improved v2 checking .mb too
            gen_svc = app.state.root_ctx.get("qc_ai_generator")
            captured_prompts = []

            async def _fake_llm(messages, **_kw):
                captured_prompts.append(messages[-1]["content"])
                v2_src = v1_src.replace('not scene.endswith(".ma")', 'not scene.endswith((".ma", ".mb"))')
                return _json.dumps({
                    "name": "some_other_name_ignored",
                    "target": "server",
                    "app_name": None,
                    "triggers": ["manual"],
                    "description": "Checks scene ends with .ma or .mb",
                    "explanation": "Updated rule to allow both .ma and .mb files.",
                    "sample_input": {"scenefile": "D:/shot010.mb"},
                    "source_code": v2_src,
                })

            orig_call = gen_svc._call_llm
            gen_svc._call_llm = _fake_llm
            try:
                r2 = client.post(
                    "/qc/ai/chat",
                    json={
                        "message": "Also allow .mb files",
                        "editing_rule": "naming_check",
                        "model": "test-model",
                    },
                )
            finally:
                gen_svc._call_llm = orig_call

            assert r2.status_code == 200
            body2 = r2.json()
            assert body2["generated"]["name"] == "naming_check"  # kept exact same name!
            assert body2["generated"]["edited"] is True
            assert body2["dry_run"]["passed"] is True  # .mb now passes!
            assert "Current source code of `plugins/qc/naming_check.py`" in captured_prompts[0]
            assert 'endswith((".ma", ".mb"))' in (qc_dir / "naming_check.py").read_text(encoding="utf-8")

            # 3. Built-in plugin cannot be deleted; generated plugin can be deleted cleanly
            assert client.delete("/qc/plugins/playblast_output_qc").status_code == 400
            assert client.delete("/qc/plugins/naming_check").status_code == 200
            assert not (qc_dir / "naming_check.py").exists()
            assert client.get("/qc/plugins/naming_check").status_code == 404
    finally:
        _cleanup_sys(pkg_root)
