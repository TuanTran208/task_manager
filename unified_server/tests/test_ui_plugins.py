"""Tests for the plugin-first UI architecture (provider.ui_registry + toggleable UI plugins)."""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Settings
from plugins.providers.ui_registry import UIRegistryService, prefers_html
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


def test_ui_registry_lifo_disposal_and_prefers_html():
    assert prefers_html("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8") is True
    assert prefers_html("text/html", {"format": "json"}) is False
    assert prefers_html("application/json, text/html") is False
    assert prefers_html("application/json") is False
    assert prefers_html("*/*") is False
    assert prefers_html("") is False

    reg = UIRegistryService()
    d_nav = reg.register_nav({"id": "custom", "label": "Custom", "href": "/custom", "order": 15})
    d_asset = reg.register_asset({"id": "custom.css", "kind": "css", "url": "/custom.css", "targets": ["app"]})
    d_slot = reg.register_slot({"id": "custom.slot", "slot": "header.right", "html": "<span>TA</span>", "targets": ["*"]})
    d_mode = reg.register_mode({"id": "ta_review", "label": "TA Review", "order": 40})
    d_view = reg.register_browser_view("custom.view", r"^/custom/?$", lambda _req, _p: "HTML")

    m_app = reg.manifest(target="app")
    assert any(n["id"] == "custom" for n in m_app["nav"])
    assert any(a["id"] == "custom.css" for a in m_app["assets"])
    assert any(s["id"] == "custom.slot" for s in m_app["slots"])
    assert any(m["id"] == "ta_review" for m in m_app["modes"])
    assert reg.resolve_browser_view("/custom", None) == "HTML"

    # Target filtering excludes app-only asset from dashboard
    m_dash = reg.manifest(target="dashboard")
    assert not any(a["id"] == "custom.css" for a in m_dash["assets"])

    # Dispose everything cleanly
    d_view()
    d_mode()
    d_slot()
    d_asset()
    d_nav()
    m_after = reg.manifest(target="app")
    assert not any(n["id"] == "custom" for n in m_after["nav"])
    assert not any(a["id"] == "custom.css" for a in m_after["assets"])
    assert not any(s["id"] == "custom.slot" for s in m_after["slots"])
    assert not any(m["id"] == "ta_review" for m in m_after["modes"])
    assert reg.resolve_browser_view("/custom", None) is None


def test_browser_content_negotiation_preserves_json_api(tmp_path):
    app = _make_test_app(tmp_path)
    browser_hdr = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    json_hdr = {"Accept": "application/json"}

    with TestClient(app) as client:
        # Create one job for /jobs/{id} test
        r = client.post(
            "/jobs",
            json={
                "kind": "playblast",
                "title": "UI Test Job",
                "project": "demo",
                "user": "artist",
                "config": {},
                "tasks": [{"type": "playblast", "app_name": "Maya", "payload": {"scenefile": "a.ma"}}],
            },
        )
        job_id = r.json()["job_id"]

        # /plugins: default & JSON -> JSON; browser -> HTML; ?format=json -> JSON
        r_p_def = client.get("/plugins")
        assert r_p_def.status_code == 200 and isinstance(r_p_def.json(), list)

        r_p_json = client.get("/plugins", headers=json_hdr)
        assert r_p_json.status_code == 200 and isinstance(r_p_json.json(), list)

        r_p_html = client.get("/plugins", headers=browser_hdr)
        assert r_p_html.status_code == 200
        assert "text/html" in r_p_html.headers["content-type"]
        assert "Plugin &amp; Fiber Manager" in r_p_html.text

        r_p_override = client.get("/plugins?format=json", headers=browser_hdr)
        assert r_p_override.status_code == 200 and isinstance(r_p_override.json(), list)

        # /jobs and /jobs/{id}: JSON for API, HTML for browser
        r_j_def = client.get("/jobs")
        assert r_j_def.status_code == 200 and isinstance(r_j_def.json(), list)

        r_j_html = client.get("/jobs", headers=browser_hdr)
        assert r_j_html.status_code == 200
        assert "text/html" in r_j_html.headers["content-type"]
        assert "Job Explorer" in r_j_html.text

        r_jd_json = client.get(f"/jobs/{job_id}", headers=json_hdr)
        assert r_jd_json.status_code == 200 and r_jd_json.json()["id"] == job_id

        r_jd_html = client.get(f"/jobs/{job_id}", headers=browser_hdr)
        assert r_jd_html.status_code == 200
        assert "text/html" in r_jd_html.headers["content-type"]
        assert "Job Explorer" in r_jd_html.text

        # Dedicated /ui/plugins, /ui/jobs, /dashboard routes
        assert client.get("/ui/plugins").status_code == 200
        assert client.get("/ui/jobs").status_code == 200
        assert client.get("/dashboard").status_code == 200


def test_ui_plugins_live_toggle_and_zero_leak_teardown(tmp_path):
    app = _make_test_app(tmp_path)
    browser_hdr = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}

    with TestClient(app) as client:
        # 1. Manifest starts with all UI plugins active
        m = client.get("/ui/manifest?target=app").json()
        nav_ids = {n["id"] for n in m["nav"]}
        asset_ids = {a["id"] for a in m["assets"]}
        assert {"app", "dashboard", "jobs", "plugins", "qc_studio", "legacy_ui"}.issubset(nav_ids)
        assert {"ui_shell.css", "app_ux.css", "app_ux.js"}.issubset(asset_ids)

        # 2. Disable feature.app_ux_plugin -> /app overlay assets disappear cleanly
        client.post("/plugins/feature.app_ux_plugin/toggle", json={"disabled": True})
        m2 = client.get("/ui/manifest?target=app").json()
        assert "app_ux.js" not in {a["id"] for a in m2["assets"]}
        assert "app_ux.css" not in {a["id"] for a in m2["assets"]}

        # 3. Disable feature.dashboard_ui -> /dashboard returns 404 while /jobs REST stays 200
        client.post("/plugins/feature.dashboard_ui/toggle", json={"disabled": True})
        assert client.get("/dashboard").status_code == 404
        assert client.get("/jobs").status_code == 200
        assert "dashboard" not in {n["id"] for n in client.get("/ui/manifest").json()["nav"]}

        # 4. Disable feature.plugins_ui -> /plugins falls back to JSON even for browser Accept:text/html
        client.post("/plugins/feature.plugins_ui/toggle", json={"disabled": True})
        assert client.get("/ui/plugins").status_code == 404
        r_fallback = client.get("/plugins", headers=browser_hdr)
        assert r_fallback.status_code == 200
        assert "application/json" in r_fallback.headers["content-type"]

        # 5. Disable feature.ui_shell -> /ui/manifest returns 404 and /jobs browser view falls back to JSON
        client.post("/plugins/feature.ui_shell/toggle", json={"disabled": True})
        assert client.get("/ui/manifest").status_code == 404
        r_jobs_fallback = client.get("/jobs", headers=browser_hdr)
        assert r_jobs_fallback.status_code == 200
        assert "application/json" in r_jobs_fallback.headers["content-type"]

        # 6. Re-enable feature.ui_shell & feature.dashboard_ui -> restored cleanly
        client.post("/plugins/feature.ui_shell/toggle", json={"disabled": False})
        client.post("/plugins/feature.dashboard_ui/toggle", json={"disabled": False})
        assert client.get("/ui/manifest").status_code == 200
        assert client.get("/dashboard").status_code == 200


def test_legacy_ui_uses_post_buttons_and_loader_hook(tmp_path):
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        client.post(
            "/jobs",
            json={
                "kind": "playblast",
                "title": "Legacy Check",
                "project": "demo",
                "user": "artist",
                "config": {},
                "tasks": [{"type": "playblast", "app_name": "Maya", "payload": {"scenefile": "b.ma"}}],
            },
        )
        r = client.get("/ui")
        assert r.status_code == 200
        assert "/retry_failed','POST'" in r.text
        assert "/cancel','POST'" in r.text
        assert "/ui-ext/ui-loader.js" in r.text
