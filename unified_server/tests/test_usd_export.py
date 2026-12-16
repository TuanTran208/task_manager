"""Tests for the USD Export plugin (feature.usd_export, qc.usd_export_qc, handlers.usd_export)."""
from __future__ import annotations

import ast
import os
import sys
import types
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Settings
from plugins.providers.qc_engine import validate_qc_source
from server import create_app


def _make_test_app(tmp_path: Path):
    s = Settings()
    s.data_dir = tmp_path / "data"
    s.reaper_sec = 60
    return create_app(
        s,
        enable_mcp=False,
        enable_spawn=False,
        enable_hmr=False,
        run_reaper_loop=False,
    )


def test_usd_export_plugin_registration_and_reversible_toggle(tmp_path):
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        # Both USD plugins are active
        plugins = client.get("/plugins").json()
        assert any(p["id"] == "feature.usd_export" and p["state"] == "active" for p in plugins)
        assert any(p["id"] == "qc.usd_export_qc" and p["state"] == "active" for p in plugins)

        # Task catalog exposes usd_export
        types_list = [t["type"] for t in client.get("/task_types").json()]
        assert "usd_export" in types_list

        # /usd/status and /usd/recent respond
        st = client.get("/usd/status")
        assert st.status_code == 200
        assert st.json()["plugin"] == "feature.usd_export"
        assert client.get("/usd/recent").status_code == 200

        # Disable feature.usd_export -> routes and task schema vanish cleanly
        t_off = client.post("/plugins/feature.usd_export/toggle", json={"disabled": True})
        assert t_off.status_code == 200
        assert client.get("/usd/status").status_code == 404
        assert client.get("/usd/recent").status_code == 404
        assert "usd_export" not in [t["type"] for t in client.get("/task_types").json()]

        # Re-enable -> restored cleanly
        t_on = client.post("/plugins/feature.usd_export/toggle", json={"disabled": False})
        assert t_on.status_code == 200
        assert client.get("/usd/status").status_code == 200
        assert "usd_export" in [t["type"] for t in client.get("/task_types").json()]


def test_usd_export_job_lifecycle_and_qc_verification(tmp_path):
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        pid = os.getpid()
        client.post(
            "/workers/register",
            json={"pid": pid, "app_name": "Maya", "metadata": {"handlers": ["usd_export"]}},
        )

        # Create real dummy USD + manifest files
        out_dir = tmp_path / "publish" / "layout"
        out_dir.mkdir(parents=True)
        usd_file = out_dir / "Baron.usd"
        usd_file.write_text("#usda 1.0\n", encoding="utf-8")
        manifest = out_dir / "export_manifest.yaml"
        manifest.write_text("assets:\n  - Baron.usd\n", encoding="utf-8")

        # 1. Passing job
        r = client.post(
            "/jobs",
            json={
                "kind": "usd_export",
                "title": "USD Layout Export",
                "project": "demo",
                "user": "artist",
                "config": {},
                "tasks": [{
                    "type": "usd_export",
                    "app_name": "Maya",
                    "payload": {
                        "scenefile": "D:/demo/seq010_layout.ma",
                        "output_dir": str(out_dir),
                        "pipeline_step": "layout",
                    },
                }],
            },
        )
        assert r.status_code == 200
        job_id = r.json()["job_id"]

        claim = client.post("/tasks/claim", json={"pid": pid, "app_name": "Maya"})
        assert claim.status_code == 200
        task_id = claim.json()["id"]

        comp = client.post(
            f"/tasks/{task_id}/complete",
            json={
                "ok": True,
                "result": {
                    "output": str(manifest),
                    "output_dir": str(out_dir),
                    "manifest": str(manifest),
                    "exported": [str(usd_file)],
                    "qc": True,
                },
            },
        )
        assert comp.status_code == 200

        job = client.get(f"/jobs/{job_id}").json()
        res = job["tasks"][0]["result"]
        assert "usd_export_qc" in res["qc_report"]["rules_run"]
        assert res["qc_report"]["passed"] is True

        # /usd/recent lists the job
        recent = client.get("/usd/recent").json()
        assert any(j["id"] == job_id for j in recent)

        # 2. Failing QC when exported USD file is missing
        r2 = client.post(
            "/jobs",
            json={
                "kind": "usd_export",
                "title": "USD Missing Output",
                "project": "demo",
                "user": "artist",
                "config": {},
                "tasks": [{
                    "type": "usd_export",
                    "app_name": "Maya",
                    "payload": {"scenefile": "D:/demo/bad.ma", "output_dir": str(out_dir)},
                }],
            },
        )
        job2_id = r2.json()["job_id"]
        t2_id = client.post("/tasks/claim", json={"pid": pid, "app_name": "Maya"}).json()["id"]
        client.post(
            f"/tasks/{t2_id}/complete",
            json={
                "ok": True,
                "result": {
                    "output": str(out_dir / "missing.usd"),
                    "exported": [str(out_dir / "missing.usd")],
                    "qc": True,
                },
            },
        )
        job2 = client.get(f"/jobs/{job2_id}").json()
        res2 = job2["tasks"][0]["result"]
        assert res2["qc_report"]["passed"] is False
        assert any(i["code"] == "USD_FILE_NOT_FOUND" for i in res2["qc_report"]["issues"])


def test_usd_assembly_endpoints_delegate_to_unmodified_workflow(tmp_path, monkeypatch):
    # Create a fake external usd-workflow checkout without modifying any repo files
    fake_repo = tmp_path / "usd-workflow"
    pkg_dir = fake_repo / "src" / "usd_pipeline"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "scaffold_shot.py").write_text(
        "def scaffold_shot(shot_dir, shot_name, manifest=None, version=None, frame_range=None, fps=None):\n"
        "    return f'{shot_dir}/{shot_name}.usda'\n"
        "def add_animation(shot_dir, shot_name, manifest=None, version=None):\n"
        "    return f'{shot_dir}/{shot_name}_anim.usda'\n",
        encoding="utf-8",
    )
    (pkg_dir / "scaffold_sequence.py").write_text(
        "def scaffold_sequence(seq_dir, seq_name, shot_table, layout_manifest, version=None):\n"
        "    return f'{seq_dir}/{seq_name}.usda'\n"
        "def rebuild_sequence_animation(seq_dir, seq_name):\n"
        "    return f'{seq_dir}/{seq_name}_animation.usda'\n",
        encoding="utf-8",
    )

    # Clear any cached modules before/after
    monkeypatch.setenv("USD_WORKFLOW_PATH", str(fake_repo))
    for k in list(sys.modules):
        if k == "usd_pipeline" or k.startswith("usd_pipeline."):
            monkeypatch.delitem(sys.modules, k, raising=False)

    app = _make_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            st = client.get("/usd/status").json()
            assert st["modules"]["scaffold_shot"] is True
            assert st["modules"]["scaffold_sequence"] is True

            r1 = client.post("/usd/scaffold_shot", json={
                "shot_dir": "/shots/sh010",
                "shot_name": "sh010",
                "manifest": "/pub/export_manifest.yaml",
            })
            assert r1.status_code == 200
            assert r1.json() == {"ok": True, "path": "/shots/sh010/sh010.usda"}

            r2 = client.post("/usd/add_animation", json={
                "shot_dir": "/shots/sh010",
                "shot_name": "sh010",
                "manifest": "/pub/anim",
            })
            assert r2.status_code == 200
            assert r2.json() == {"ok": True, "path": "/shots/sh010/sh010_anim.usda"}

            r3 = client.post("/usd/scaffold_sequence", json={
                "seq_dir": "/seq/SEQ010",
                "seq_name": "SEQ010",
                "shot_table": "/pub/SEQ010_manifest.yaml",
                "layout_manifest": "/pub/layout",
            })
            assert r3.status_code == 200
            assert r3.json() == {"ok": True, "path": "/seq/SEQ010/SEQ010.usda"}

            r4 = client.post("/usd/rebuild_sequence_animation", json={
                "seq_dir": "/seq/SEQ010",
                "seq_name": "SEQ010",
            })
            assert r4.status_code == 200
            assert r4.json() == {"ok": True, "path": "/seq/SEQ010/SEQ010_animation.usda"}
    finally:
        for k in list(sys.modules):
            if k == "usd_pipeline" or k.startswith("usd_pipeline."):
                sys.modules.pop(k, None)
        for p in (str(fake_repo), str(fake_repo / "src")):
            if p in sys.path:
                sys.path.remove(p)


def test_usd_qc_passes_ast_guard_and_handler_is_stdlib_only():
    # 1. QC plugin must pass static AST safety validation
    qc_src = (ROOT / "plugins" / "qc" / "usd_export_qc.py").read_text(encoding="utf-8")
    validate_qc_source(qc_src)

    # 2. Maya handler must import only stdlib at module top level
    handler_src = (ROOT / "handlers" / "usd_export.py").read_text(encoding="utf-8")
    tree = ast.parse(handler_src)
    allowed = {"__future__", "os", "re", "sys"}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in allowed
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] in allowed


def test_maya_usd_export_handler_execution_and_prompt_restore(tmp_path, monkeypatch):
    import handlers.usd_export as usd_handler

    # Stub maya.cmds
    prompt_state = {"prompt": True, "opened": []}

    class _FakeCmds:
        @staticmethod
        def file(*args, **kwargs):
            if kwargs.get("q") and kwargs.get("prompt"):
                return prompt_state["prompt"]
            if "prompt" in kwargs:
                prompt_state["prompt"] = kwargs["prompt"]
                return None
            if kwargs.get("open"):
                prompt_state["opened"].append(args[0])
                return args[0]
            return None

    fake_maya = types.ModuleType("maya")
    fake_maya.cmds = _FakeCmds
    monkeypatch.setitem(sys.modules, "maya", fake_maya)
    monkeypatch.setitem(sys.modules, "maya.cmds", _FakeCmds)

    # Stub external usd_pipeline modules
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    exported_usd = out_dir / "Baron.usd"
    exported_usd.write_text("#usda 1.0\n", encoding="utf-8")
    manifest_file = out_dir / "export_manifest.yaml"
    manifest_file.write_text("assets: [Baron.usd]\n", encoding="utf-8")

    calls = {}
    fake_pkg = types.ModuleType("usd_pipeline")
    fake_export = types.ModuleType("usd_pipeline.export_maya_to_usd")
    fake_shot_table = types.ModuleType("usd_pipeline.maya_shot_table")

    def _fake_write_shot_table(path, sequence):
        calls["shot_table"] = (path, sequence)
        return types.SimpleNamespace(start=1001.0, end=1120.0)

    def _fake_export_assets(output_dir, **kwargs):
        calls["export_assets"] = (output_dir, kwargs)
        return [str(exported_usd)]

    fake_shot_table.write_shot_table = _fake_write_shot_table
    fake_export.export_assets = _fake_export_assets
    monkeypatch.setitem(sys.modules, "usd_pipeline", fake_pkg)
    monkeypatch.setitem(sys.modules, "usd_pipeline.export_maya_to_usd", fake_export)
    monkeypatch.setitem(sys.modules, "usd_pipeline.maya_shot_table", fake_shot_table)

    result = usd_handler.run(
        {
            "scenefile": "D:\\shows\\SEQ010_layout.ma",
            "output_dir": str(out_dir),
            "pipeline_step": "layout",
            "namespaces": "Baron, Hero",
            "shot_table_path": str(out_dir / "SEQ010_manifest.yaml"),
            "sequence": "SEQ010",
        },
        ctx=None,
    )

    # Prompt restored to True in finally
    assert prompt_state["prompt"] is True
    assert prompt_state["opened"] == ["D:/shows/SEQ010_layout.ma"]
    assert calls["shot_table"][1] == "SEQ010"
    assert calls["export_assets"][1]["namespaces"] == ["Baron", "Hero"]
    assert calls["export_assets"][1]["frame_range"] == (1001.0, 1120.0)
    assert result["exported"] == [str(exported_usd)]
    assert result["manifest"] == str(manifest_file).replace("\\", "/")
    assert result["qc"] is True


def test_usd_qc_fails_when_exported_empty_even_with_output_set(tmp_path):
    from plugins.qc.usd_export_qc import check_usd_export

    # Finding #1: exported=[] with non-empty output must NOT false-pass
    res = check_usd_export({"output": str(tmp_path / "nonexistent.usd"), "exported": [], "qc": True})
    assert res.passed is False
    assert any(i.code == "USD_NO_EXPORTS" for i in res.issues)

    # Also validate output when exported key is omitted (e.g. direct /qc/run dry-run)
    res2 = check_usd_export({"output": str(tmp_path / "missing.usd")})
    assert res2.passed is False
    assert any(i.code == "USD_FILE_NOT_FOUND" for i in res2.issues)


def test_builtin_usd_qc_cannot_be_deleted_and_recent_filters_before_limit(tmp_path):
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        # Finding #2: built-in usd_export_qc is protected from DELETE /qc/plugins/{name}
        del_r = client.delete("/qc/plugins/usd_export_qc")
        assert del_r.status_code == 400
        assert (ROOT / "plugins" / "qc" / "usd_export_qc.py").is_file()

        # Finding #4: GET /usd/recent?limit=1 still finds older USD job behind newer non-USD jobs
        r_usd = client.post(
            "/jobs",
            json={
                "kind": "usd_export",
                "title": "Older USD Export",
                "project": "demo",
                "user": "artist",
                "config": {},
                "tasks": [{"type": "usd_export", "app_name": "Maya", "payload": {"scenefile": "a.ma"}}],
            },
        )
        usd_job_id = r_usd.json()["job_id"]

        for i in range(3):
            client.post(
                "/jobs",
                json={
                    "kind": "playblast",
                    "title": f"Newer Playblast {i}",
                    "project": "demo",
                    "user": "artist",
                    "config": {},
                    "tasks": [{"type": "playblast", "app_name": "Maya", "payload": {"scenefile": f"p{i}.ma"}}],
                },
            )

        recent = client.get("/usd/recent?limit=1").json()
        assert len(recent) == 1
        assert recent[0]["id"] == usd_job_id


def test_parse_frame_range_supports_negative_frames():
    from handlers.usd_export import _parse_frame_range

    # Finding #3: negative start and/or end frames parse cleanly
    assert _parse_frame_range("-10-100") == (-10.0, 100.0)
    assert _parse_frame_range("-50--10") == (-50.0, -10.0)
    assert _parse_frame_range("-10:100.5") == (-10.0, 100.5)
    assert _parse_frame_range("1001, 1100") == (1001.0, 1100.0)

