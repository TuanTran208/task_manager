"""Tier 3 Server & Plugin integration tests via FastAPI TestClient."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings
from server import create_app


def _make_test_app(tmp_path: Path, **kwargs):
    s = Settings()
    s.data_dir = tmp_path / "data"
    s.reaper_sec = 60
    return create_app(
        s,
        enable_mcp=False,
        enable_spawn=False,
        enable_hmr=False,
        run_reaper_loop=False,
        **kwargs,
    )


def test_full_rest_and_plugin_toggle_lifecycle(tmp_path):
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        # 1. Health & task catalog
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        r = client.get("/task_types")
        assert r.status_code == 200
        types_list = [t["type"] for t in r.json()]
        assert "playblast" in types_list
        assert "qc_validate" in types_list

        # 2. Register worker with dynamic handlers metadata
        pid = os.getpid()
        r = client.post(
            "/workers/register",
            json={
                "pid": pid,
                "app_name": "Maya",
                "metadata": {"handlers": ["playblast", "qc_validate"]},
            },
        )
        assert r.status_code == 200

        # Task catalog now reports available_on_worker
        r = client.get("/task_types")
        pb_spec = next(t for t in r.json() if t["type"] == "playblast")
        assert pb_spec.get("available_on_worker") is True

        # Workers & Clients both see the registered worker
        assert len(client.get("/workers").json()) == 1
        assert len(client.get("/clients").json()) == 1

        # 3. Create job -> claim -> heartbeat -> complete (triggers built-in playblast_output_qc!)
        out_mp4 = tmp_path / "shot010.mp4"
        out_mp4.write_bytes(b"fake-mp4-data")

        r = client.post(
            "/jobs",
            json={
                "kind": "playblast",
                "title": "Test Playblast",
                "project": "demo",
                "user": "artist",
                "config": {},
                "tasks": [{
                    "type": "playblast",
                    "app_name": "Maya",
                    "payload": {"scenefile": "D:/demo/sh010.ma", "seq": "sq010", "shot": "sh010"},
                }],
            },
        )
        assert r.status_code == 200
        job_id = r.json()["job_id"]

        claim = client.post("/tasks/claim", json={"pid": pid, "app_name": "Maya"})
        assert claim.status_code == 200
        task_id = claim.json()["id"]

        hb = client.post(f"/tasks/{task_id}/heartbeat", json={"pid": pid})
        assert hb.status_code == 200 and hb.json()["ok"] is True

        comp = client.post(
            f"/tasks/{task_id}/complete",
            json={"ok": True, "result": {"output": str(out_mp4), "qc": True}},
        )
        assert comp.status_code == 200

        job = client.get(f"/jobs/{job_id}").json()
        task_res = job["tasks"][0]["result"]
        assert task_res["qc"] is True
        assert "playblast_output_qc" in task_res["qc_report"]["rules_run"]
        assert task_res["qc_report"]["passed"] is True

        # 4. /plugins inspection + live unmount/remount of /ui via toggle
        assert client.get("/ui").status_code == 200
        plugins = client.get("/plugins").json()
        assert any(p["id"] == "feature.legacy_ui" and p["state"] == "active" for p in plugins)

        t_off = client.post("/plugins/feature.legacy_ui/toggle", json={"disabled": True})
        assert t_off.status_code == 200
        assert client.get("/ui").status_code == 404

        t_on = client.post("/plugins/feature.legacy_ui/toggle", json={"disabled": False})
        assert t_on.status_code == 200
        assert client.get("/ui").status_code == 200


def test_websocket_connection_and_registration(tmp_path):
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            reg = ws.receive_json()
            assert reg["type"] == "registration"
            ws.send_json({"pid": os.getpid(), "app_name": "Python", "metadata": {"role": "test"}})
            ack = ws.receive_json()
            assert ack["type"] == "registered"
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"


def test_mcp_read_only_interceptor_and_graceful_startup(tmp_path):
    s = Settings()
    s.data_dir = tmp_path / "data_mcp"
    s.reaper_sec = 60
    app = create_app(
        s,
        enable_mcp=True,
        enable_spawn=False,
        enable_hmr=False,
        run_reaper_loop=False,
        mcp_read_only=True,
    )
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        plugins = {p["id"]: p for p in client.get("/plugins").json()}
        assert plugins["feature.mcp_server"]["state"] == "active"
        assert "read_only_store" in plugins["feature.mcp_server"]["intercept"]


def test_health_defaults_and_spawned_by_server_guard(tmp_path):
    import maya_worker

    # Interactive Maya (no UNIFIED_SPAWNED_BY_SERVER / UNIFIED_TASK_JOB_ID) skips start_if_spawned
    old_spawned = os.environ.pop("UNIFIED_SPAWNED_BY_SERVER", None)
    old_job = os.environ.pop("UNIFIED_TASK_JOB_ID", None)
    try:
        assert maya_worker.is_spawned_by_server() is False
        assert maya_worker.start_if_spawned() is None
    finally:
        if old_spawned is not None:
            os.environ["UNIFIED_SPAWNED_BY_SERVER"] = old_spawned
        if old_job is not None:
            os.environ["UNIFIED_TASK_JOB_ID"] = old_job

    # Server /health exposes USERNAME & VSPROJECT defaults; UNIFIED_SPAWNED_WORKERS_ONLY enforces guard
    old_only = os.environ.get("UNIFIED_SPAWNED_WORKERS_ONLY")
    os.environ["UNIFIED_SPAWNED_WORKERS_ONLY"] = "1"
    try:
        app = _make_test_app(tmp_path)
        with TestClient(app) as client:
            h = client.get("/health").json()
            assert h["default_user"]
            assert h["spawned_workers_only"] is True

            # Interactive artist Maya (spawned_by_server missing/False) -> rejected (403)
            r_reject = client.post(
                "/workers/register",
                json={"pid": os.getpid(), "app_name": "Maya", "metadata": {"spawned_by_server": False}},
            )
            assert r_reject.status_code == 403

            # Server-spawned Maya (spawned_by_server=True) -> accepted (200)
            r_ok = client.post(
                "/workers/register",
                json={"pid": os.getpid(), "app_name": "Maya", "metadata": {"spawned_by_server": True}},
            )
            assert r_ok.status_code == 200
    finally:
        if old_only is None:
            os.environ.pop("UNIFIED_SPAWNED_WORKERS_ONLY", None)
        else:
            os.environ["UNIFIED_SPAWNED_WORKERS_ONLY"] = old_only

