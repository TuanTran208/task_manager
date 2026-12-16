"""Core REST endpoints feature plugin (/health, /task_types, /jobs*, /workers*, /tasks/*, /clients, /dashboard)."""
from __future__ import annotations

import getpass
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import HTMLResponse

from core.context import Context
from models import ClaimIn, CompleteIn, HeartbeatIn, JobIn, WorkerRegisterIn
from plugins.providers.client_registry import ConnectedClient

logger = logging.getLogger("unified_server.plugins.job_routes")

NAME = "feature.job_routes"
PROVIDES = ()
INJECT = {
    "http_app": True,
    "store": True,
    "client_registry": True,
    "liveness": True,
    "task_catalog": True,
    "ws_dispatch": False,
    "qc_engine": False,
}

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Unified Task Server</title>
<style>
  body { font-family: system-ui, sans-serif; background: #121417; color: #e6edf3; margin: 24px; }
  h1, h2 { margin: 0 0 12px; font-weight: 600; }
  .grid { display: grid; grid-template-columns: 1fr; gap: 24px; max-width: 1100px; }
  table { width: 100%; border-collapse: collapse; background: #1b1f24; border-radius: 8px; overflow: hidden; }
  th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid #2b313a; font-size: 14px; }
  th { background: #22272e; color: #9da7b3; }
  .pill { padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; }
  .done, .idle { background: #1b4721; color: #7ee787; }
  .running, .busy { background: #1f3d5c; color: #79c0ff; }
  .pending { background: #4d3800; color: #e3b341; }
  .failed { background: #5c1f24; color: #ff7b72; }
  .cancelled, .offline { background: #30363d; color: #8b949e; }
  button { background: #2d333b; color: #e6edf3; border: 1px solid #444c56; padding: 4px 10px; border-radius: 6px; cursor: pointer; margin-right: 4px; }
  button:hover { background: #373e47; }
</style>
</head>
<body>
  <h1>Unified Task Server</h1>
  <div class="grid">
    <div>
      <h2>Connected Clients</h2>
      <table>
        <thead><tr><th>App</th><th>PID</th><th>Status</th><th>Current Task</th><th>Last Seen</th></tr></thead>
        <tbody id="clients"></tbody>
      </table>
    </div>
    <div>
      <h2>Workers (YAML Registry)</h2>
      <table>
        <thead><tr><th>App</th><th>PID</th><th>Status</th><th>Task</th><th>Last Seen</th></tr></thead>
        <tbody id="workers"></tbody>
      </table>
    </div>
    <div>
      <h2>Jobs (Persistent History)</h2>
      <table>
        <thead><tr><th>Title</th><th>Kind</th><th>Status</th><th>Progress</th><th>Created</th><th>Actions</th></tr></thead>
        <tbody id="jobs"></tbody>
      </table>
    </div>
  </div>
<script>
async function act(url, method="POST") { await fetch(url, {method}); refresh(); }
async function refresh() {
  const [clients, workers, jobs] = await Promise.all([
    fetch("/clients").then(r => r.json()),
    fetch("/workers").then(r => r.json()),
    fetch("/jobs?limit=50").then(r => r.json())
  ]);
  document.getElementById("clients").innerHTML = clients.length ? clients.map(c =>
    `<tr><td>${c.app_name}</td><td>${c.pid}</td><td><span class="pill ${c.status}">${c.status}</span></td>` +
    `<td>${c.current_task_id || "-"}</td><td>${(c.last_seen||"").slice(0,16).replace("T"," ")}</td></tr>`
  ).join("") : `<tr><td colspan="5">No clients connected</td></tr>`;

  document.getElementById("workers").innerHTML = workers.length ? workers.map(w =>
    `<tr><td>${w.app_name}</td><td>${w.pid}</td><td><span class="pill ${w.status}">${w.status}</span></td>` +
    `<td>${(w.current_task||{}).task_type||"-"} ${(w.current_task||{}).shot||""}</td>` +
    `<td>${(w.last_seen||"").slice(0,16).replace("T"," ")}</td></tr>`
  ).join("") : `<tr><td colspan="5">No workers registered</td></tr>`;

  document.getElementById("jobs").innerHTML = jobs.length ? jobs.map(j => {
    const done = j.tasks.filter(t => t.status === "done").length;
    return `<tr><td>${j.title}</td><td>${j.kind}</td><td><span class="pill ${j.status}">${j.status}</span></td>` +
      `<td>${done}/${j.tasks.length}</td><td>${(j.created||"").slice(0,16).replace("T"," ")}</td>` +
      `<td><button onclick="act('/jobs/${j.id}/retry_failed')">Retry</button>` +
      `<button onclick="act('/jobs/${j.id}/cancel')">Cancel</button>` +
      `<button onclick="act('/jobs/${j.id}','DELETE')">Delete</button></td></tr>`;
  }).join("") : `<tr><td colspan="6">No jobs yet</td></tr>`;
}
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""


def collect_workers(store: Any, liveness_svc: Any, app_name: Optional[str] = None) -> List[Dict[str, Any]]:
    """Enrich registered YAML workers with live PID state and active task info."""
    all_workers = store.list_all_workers()
    workers_map: Dict[int, dict] = {}
    for w in all_workers:
        pid = w.get("pid")
        if pid is not None:
            workers_map[int(pid)] = w

    running_by_pid: Dict[int, Dict[str, Any]] = {}
    for job in store.list_jobs(limit=200, include_archive=False):
        for t in job.get("tasks") or []:
            if t.get("status") == "running" and t.get("worker_pid") is not None:
                payload = t.get("payload") or {}
                shot = "-".join(p for p in (payload.get("seq"), payload.get("shot")) if p)
                running_by_pid[int(t["worker_pid"])] = {
                    "job_id": job.get("id"),
                    "job_title": job.get("title"),
                    "task_id": t.get("id"),
                    "task_type": t.get("type"),
                    "shot": shot,
                }

    results: List[Dict[str, Any]] = []
    for pid, info in workers_map.items():
        w_app = str(info.get("app_name") or "")
        if app_name and w_app.lower() != app_name.lower():
            continue
        alive = liveness_svc.worker_is_alive(pid, w_app)
        current = running_by_pid.get(pid)
        if not alive:
            status = "offline"
        elif current is not None:
            status = "busy"
        else:
            status = "idle"
        results.append({
            "pid": pid,
            "app_name": w_app,
            "alive": alive,
            "status": status,
            "current_task": current,
            "metadata": info.get("metadata") or {},
            "registered": info.get("registered"),
            "last_seen": info.get("last_seen"),
            "launched_by_job": info.get("launched_by_job"),
        })

    order = {"busy": 0, "idle": 1, "offline": 2}
    results.sort(key=lambda w: (order.get(w["status"], 9), w["app_name"], w["pid"]))
    return results


def _format_qc_report(raw_results: List[Dict[str, Any]], *, realm: str = "default") -> Dict[str, Any]:
    """Normalize server + DCC QC results into a unified per-item PASS/FAIL report with log lines."""
    normalized: List[Dict[str, Any]] = []
    all_issues: List[Dict[str, Any]] = []
    log_lines: List[str] = []

    for r in raw_results:
        rule_name = str(r.get("rule") or r.get("name") or "unnamed")
        target = str(r.get("target") or "server")
        passed = bool(r.get("passed", False))
        issues = list(r.get("issues") or [])
        auto_fixed = int(r.get("auto_fixed", 0))
        duration_ms = round(float(r.get("duration_ms", 0.0)), 2)

        item = {
            "rule": rule_name,
            "target": target,
            "passed": passed,
            "issues": issues,
            "auto_fixed": auto_fixed,
            "duration_ms": duration_ms,
        }
        normalized.append(item)
        all_issues.extend(issues)

        tag = "PASS" if passed else "FAIL"
        if not issues:
            extra = f" (auto-fixed {auto_fixed})" if auto_fixed else ""
            log_lines.append(f"[{tag}] {rule_name} ({target}) - 0 issue(s){extra}")
        else:
            log_lines.append(f"[{tag}] {rule_name} ({target}) - {len(issues)} issue(s)")
            for iss in issues:
                sev = str(iss.get("severity") or "error").upper()
                code = str(iss.get("code") or "QC")
                msg = str(iss.get("message") or "")
                tgt = str(iss.get("target") or "")
                loc = f" @ {tgt}" if tgt else ""
                log_lines.append(f"    - [{sev} {code}] {msg}{loc}")

    passed_count = sum(1 for item in normalized if item["passed"])
    failed_count = len(normalized) - passed_count
    overall_passed = failed_count == 0

    return {
        "realm": realm,
        "passed": overall_passed,
        "passed_count": passed_count,
        "failed_count": failed_count,
        "total_count": len(normalized),
        "rules_run": [item["rule"] for item in normalized],
        "issues": all_issues,
        "results": normalized,
        "log_lines": log_lines,
    }


def _write_qc_log_file(report_dir: Any, job_id: str, title: str, report: Dict[str, Any]) -> Optional[str]:
    try:
        report_dir.mkdir(parents=True, exist_ok=True)
        path = report_dir / f"{job_id}_qc.log"
        header = [
            f"QC Report for Job: {job_id} ({title})",
            f"Summary: {'PASS' if report['passed'] else 'FAIL'} "
            f"({report['passed_count']} passed, {report['failed_count']} failed, {report['total_count']} total)",
            "-" * 60,
        ]
        lines = header + list(report.get("log_lines") or ["(No QC rules executed)"])
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)
    except Exception:
        logger.exception("Failed writing QC log file for job %s", job_id)
        return None


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    settings = config["settings"]
    http_app = ctx.http_app
    store = ctx.store
    registry = ctx.client_registry
    liveness_svc = ctx.liveness
    task_catalog = ctx.task_catalog
    ws_dispatch = ctx.ws_dispatch
    qc_engine = ctx.qc_engine

    router = APIRouter()

    def _require_job(job_id: str) -> dict:
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"job not found: {job_id}")
        return job

    @router.get("/health")
    def health() -> Dict[str, Any]:
        workers = collect_workers(store, liveness_svc)
        online = sum(1 for w in workers if w["alive"])
        default_user = os.environ.get("USERNAME") or os.environ.get("USER") or getpass.getuser()
        default_project = (os.environ.get("VSPROJECT") or "").strip().strip('"').strip("'")
        return {
            "status": "ok",
            "version": "1.0.0",
            "mcp_enabled": bool(getattr(http_app.app.state, "mcp_enabled", False)),
            "workers_online": online,
            "default_user": default_user,
            "default_project": default_project,
            "spawned_workers_only": os.environ.get("UNIFIED_SPAWNED_WORKERS_ONLY", "0") == "1",
        }

    @router.get("/task_types")
    def get_task_types() -> List[Dict[str, Any]]:
        return task_catalog.list_task_types()

    @router.post("/jobs")
    async def post_job(body: JobIn) -> Dict[str, Any]:
        tasks_data = [t.model_dump() for t in body.tasks]
        job_config = dict(body.config or {})
        instant_qc_completions: Dict[int, Dict[str, Any]] = {}

        # Auto-wire approved production QC items whenever a qc_validate task is submitted
        if qc_engine is not None:
            server_qc_by_idx: Dict[str, List[Dict[str, Any]]] = {}
            for idx, t in enumerate(tasks_data):
                if t.get("type") != "qc_validate":
                    continue
                payload = dict(t.get("payload") or {})
                scenefile = str(payload.get("scenefile") or "").strip().strip('"').strip("'")
                if scenefile:
                    payload["scenefile"] = scenefile.replace("\\", "/")
                rule_names = payload.get("rule_names")
                if isinstance(rule_names, list) and len(rule_names) == 0:
                    rule_names = None

                # 1. Run all matching approved server-side QC rules immediately
                srv_rep = qc_engine.run_server_rules(
                    {
                        "scenefile": payload.get("scenefile", ""),
                        "output": payload.get("output", ""),
                        "seq": payload.get("seq", ""),
                        "shot": payload.get("shot", ""),
                        "payload": payload,
                    },
                    rule_names=rule_names,
                )
                srv_results = [
                    {**r, "target": "server"} for r in (srv_rep.get("results") or [])
                ]

                # 2. Populate approved DCC checks unless caller already provided explicit checks
                if not payload.get("checks"):
                    dcc_tasks = qc_engine.build_dcc_tasks(
                        scenefile=payload.get("scenefile", ""),
                        seq=str(payload.get("seq") or ""),
                        shot=str(payload.get("shot") or ""),
                        rule_names=rule_names,
                        auto_fix=bool(payload.get("auto_fix", False)),
                    )
                    if dcc_tasks:
                        payload["checks"] = dcc_tasks[0]["payload"]["checks"]

                t["payload"] = payload
                if payload.get("checks"):
                    # Keep server-side results in job config to merge once Maya completes DCC checks
                    server_qc_by_idx[str(idx)] = srv_results
                else:
                    # Server-only QC job: complete immediately with full PASS/FAIL report
                    unified = _format_qc_report(srv_results, realm=qc_engine.realm)
                    instant_qc_completions[idx] = unified

            if server_qc_by_idx:
                job_config["_server_qc_results"] = server_qc_by_idx

        job_id = store.create_job(
            body.kind,
            body.title,
            body.project,
            body.user,
            job_config,
            tasks_data,
        )

        # Finalize any server-only qc_validate tasks immediately
        if instant_qc_completions:
            for idx, report in instant_qc_completions.items():
                tid = f"{job_id}-{idx}"
                log_path = _write_qc_log_file(settings.report_dir, job_id, body.title, report)
                scenefile = str((tasks_data[idx].get("payload") or {}).get("scenefile") or "")
                store.complete(
                    tid,
                    True,
                    {
                        "output": log_path or scenefile,
                        "qc": report["passed"],
                        "qc_log_path": log_path,
                        "qc_report": report,
                    },
                    None,
                )
            store.finish_job_if_complete(job_id)

        if ws_dispatch is not None:
            await ws_dispatch.dispatch_pending()
        return {"job_id": job_id}

    @router.get("/jobs")
    def list_jobs(limit: int = 50) -> List[Dict[str, Any]]:
        return store.list_jobs(limit)

    @router.get("/jobs/{job_id}")
    def get_job(job_id: str) -> Dict[str, Any]:
        return _require_job(job_id)

    @router.get("/jobs/{job_id}/qc_log")
    def get_job_qc_log(job_id: str) -> Dict[str, Any]:
        """Return aggregated per-item PASS/FAIL QC results and plain-text log for a job."""
        job = _require_job(job_id)
        combined: List[Dict[str, Any]] = []
        for t in job.get("tasks") or []:
            res = t.get("result") or {}
            rep = res.get("qc_report") if isinstance(res, dict) else None
            if isinstance(rep, dict) and isinstance(rep.get("results"), list):
                combined.extend(rep["results"])
        # Also include pre-run server QC items while a DCC qc_validate task is still pending/running
        if not combined:
            pending_srv = (job.get("config") or {}).get("_server_qc_results") or {}
            for items in pending_srv.values():
                if isinstance(items, list):
                    combined.extend(items)
        summary = _format_qc_report(combined)
        return {
            "job_id": job_id,
            "title": job.get("title"),
            "status": job.get("status"),
            **summary,
            "log_text": "\n".join(summary["log_lines"]),
        }

    @router.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> Dict[str, Any]:
        _require_job(job_id)
        store.cancel_job(job_id)
        return {"ok": True}

    @router.post("/jobs/{job_id}/retry_failed")
    async def retry_failed(job_id: str) -> Dict[str, Any]:
        job = _require_job(job_id)
        for t in job.get("tasks") or []:
            if t.get("status") == "failed" and t.get("worker_pid") is not None:
                app_name = t.get("app_name", "maya")
                cid = f"{app_name.lower()}-{t['worker_pid']}"
                await registry.set_idle(cid)

        result = {"reset": store.retry_failed(job_id)}
        if ws_dispatch is not None:
            await ws_dispatch.dispatch_pending()
        return result

    @router.delete("/jobs/{job_id}")
    def delete_job(job_id: str) -> Dict[str, Any]:
        _require_job(job_id)
        store.delete_job(job_id)
        return {"ok": True}

    @router.get("/workers")
    def list_workers(app_name: Optional[str] = None) -> List[Dict[str, Any]]:
        return collect_workers(store, liveness_svc, app_name=app_name)

    @router.post("/workers/register")
    async def register_worker(body: WorkerRegisterIn) -> Dict[str, Any]:
        meta = dict(body.metadata or {})
        if os.environ.get("UNIFIED_SPAWNED_WORKERS_ONLY", "0") == "1" and not meta.get("spawned_by_server"):
            raise HTTPException(
                status_code=403,
                detail="Worker registration rejected: only server-spawned workers are allowed (UNIFIED_SPAWNED_WORKERS_ONLY=1)",
            )
        store.register_worker(body.pid, body.app_name, meta)
        handlers = meta.get("handlers")
        if isinstance(handlers, list):
            task_catalog.record_worker_handlers(body.app_name, handlers)

        for c in await registry.all():
            if c.app_name.lower() == body.app_name.lower() and c.pid != body.pid:
                if not liveness_svc.worker_is_alive(c.pid, body.app_name):
                    await registry.remove(c.client_id)
                    logger.info("Cleaned up dead client: %s (pid=%s)", c.client_id, c.pid)

        cid = f"{body.app_name.lower()}-{body.pid}"
        existing = await registry.get(cid)
        if existing:
            existing.last_seen = datetime.now(timezone.utc).isoformat()
            existing.metadata = body.metadata or {}
            existing.status = "idle"
            existing.current_task_id = None
        else:
            await registry.add(
                ConnectedClient(
                    client_id=cid,
                    websocket=None,
                    app_name=body.app_name,
                    pid=body.pid,
                    metadata=body.metadata or {},
                    status="idle",
                )
            )
        return {"ok": True}

    @router.post("/tasks/claim")
    async def claim(body: ClaimIn) -> Any:
        store.touch_worker(body.pid)
        await registry.touch(body.pid)
        task = store.claim(body.app_name, body.pid, settings.lease_min)
        if task is None:
            return Response(status_code=204)

        cid = f"{body.app_name.lower()}-{body.pid}"
        await registry.set_busy(cid, task["id"])

        n = settings.recycle_every_n_tasks
        done = store.done_count_for_pid(body.pid) if n > 0 else 0
        out = dict(task)
        out["quit_after"] = n > 0 and done > 0 and done % n == 0
        return out

    @router.post("/tasks/{task_id}/heartbeat")
    async def heartbeat(task_id: str, body: HeartbeatIn) -> Dict[str, Any]:
        store.touch_worker(body.pid)
        await registry.touch(body.pid)
        return {"ok": store.heartbeat(task_id, body.pid, settings.lease_min)}

    @router.post("/tasks/{task_id}/complete")
    async def complete(task_id: str, body: CompleteIn) -> Dict[str, Any]:
        result_payload = dict(body.result) if isinstance(body.result, dict) else body.result

        # Run / merge production QC results automatically on task completion
        job_id = task_id.rsplit("-", 1)[0]
        pre_job = store.get_job(job_id)
        if body.ok and pre_job is not None:
            matched_task = next(
                (t for t in (pre_job.get("tasks") or []) if t.get("id") == task_id),
                None,
            )
            if matched_task is not None and not (isinstance(result_payload, dict) and result_payload.get("skipped")):
                if matched_task.get("type") == "qc_validate":
                    # Merge pre-run server QC items + DCC worker QC items into one unified report
                    idx_key = str(matched_task.get("idx", 0))
                    pre_srv = list(((pre_job.get("config") or {}).get("_server_qc_results") or {}).get(idx_key) or [])
                    dcc_raw = list((result_payload or {}).get("results") or []) if isinstance(result_payload, dict) else []
                    dcc_tagged = [{**r, "target": "dcc"} for r in dcc_raw]
                    unified = _format_qc_report(
                        pre_srv + dcc_tagged,
                        realm=qc_engine.realm if qc_engine is not None else "default",
                    )
                    if not isinstance(result_payload, dict):
                        result_payload = {}
                    log_path = _write_qc_log_file(
                        settings.report_dir, job_id, str(pre_job.get("title") or job_id), unified
                    )
                    result_payload["qc_report"] = unified
                    result_payload["qc"] = unified["passed"]
                    result_payload["qc_log_path"] = log_path
                elif qc_engine is not None:
                    qc_input = {
                        "job_id": job_id,
                        "task_id": task_id,
                        "task_type": matched_task.get("type"),
                        "payload": matched_task.get("payload") or {},
                        "scenefile": (matched_task.get("payload") or {}).get("scenefile", ""),
                        "output": (result_payload or {}).get("output", "") if isinstance(result_payload, dict) else "",
                        "result": result_payload if isinstance(result_payload, dict) else {},
                    }
                    qc_raw = qc_engine.run_server_rules(
                        qc_input,
                        trigger=matched_task.get("type"),
                    )
                    if qc_raw["rules_run"]:
                        unified = _format_qc_report(
                            [{**r, "target": "server"} for r in (qc_raw.get("results") or [])],
                            realm=qc_engine.realm,
                        )
                        if not isinstance(result_payload, dict):
                            result_payload = {}
                        result_payload["qc_report"] = unified
                        if not unified["passed"]:
                            result_payload["qc"] = False

        store.complete(task_id, body.ok, result_payload, body.error)

        job = store.get_job(job_id)
        found = False
        if job:
            for t in job.get("tasks") or []:
                if t.get("id") == task_id and t.get("worker_pid") is not None:
                    worker_pid = t["worker_pid"]
                    app_name = t.get("app_name", "maya")
                    cid = f"{app_name.lower()}-{worker_pid}"
                    await registry.set_idle(cid)
                    found = True
                    break

        if not found:
            for c in await registry.all():
                if c.current_task_id == task_id:
                    await registry.set_idle(c.client_id)
                    logger.info("Fallback: reset client %s to idle for task %s", c.client_id, task_id)
                    break

        return {"job_status": job.get("status") if job else None}

    @router.get("/clients")
    async def get_clients_list(app_name: Optional[str] = None) -> List[Dict[str, Any]]:
        clients = await registry.all(app_name=app_name)
        return [c.to_dict() for c in clients]

    @router.get("/get_clients")
    async def get_clients_legacy() -> Dict[str, Any]:
        clients = await registry.all()
        return {c["client_id"]: c for c in [c.to_dict() for c in clients]}

    @router.get("/dashboard", response_class=HTMLResponse)
    def dashboard() -> str:
        return DASHBOARD_HTML

    ctx.on_dispose(http_app.include_router(router))
