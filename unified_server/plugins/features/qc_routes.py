"""AI-Driven QC REST endpoints (/qc/plugins*, /qc/run)."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException

from core.context import Context
from models import QCApproveIn, QCAIChatIn, QCDryRunIn, QCProposeIn, QCRunIn, QCTestSceneIn
from plugins.providers.qc_ai_generator import SSOAuthRequiredError
from plugins.providers.qc_engine import QCValidationError, StaleDryRunError

logger = logging.getLogger("unified_server.plugins.qc_routes")

NAME = "feature.qc_routes"
PROVIDES = ()
INJECT = {
    "http_app": True,
    "qc_engine": True,
    "store": True,
    "task_catalog": True,
    "ws_dispatch": False,
    "qc_ai_generator": False,
}


def apply(ctx: Context, config: Dict[str, Any]) -> None:
    http_app = ctx.http_app
    qc_engine = ctx.qc_engine
    store = ctx.store
    ws_dispatch = ctx.ws_dispatch
    qc_ai_generator = ctx.qc_ai_generator

    def _require_manager():
        mgr = qc_engine.manager
        if mgr is None:
            raise HTTPException(status_code=503, detail="QCPluginManager is not configured")
        return mgr

    router = APIRouter(prefix="/qc", tags=["qc"])

    @router.get("/plugins")
    def list_qc_plugins() -> List[Dict[str, Any]]:
        mgr = _require_manager()
        return mgr.list_all_plugins()

    @router.get("/plugins/{name}")
    def get_qc_plugin(name: str) -> Dict[str, Any]:
        mgr = _require_manager()
        status = mgr.get_plugin_status(name)
        if status is None:
            raise HTTPException(status_code=404, detail=f"QC plugin not found: {name}")
        return {**status, "source_code": mgr.read_source(name)}

    @router.delete("/plugins/{name}")
    async def delete_qc_plugin(name: str) -> Dict[str, Any]:
        mgr = _require_manager()
        try:
            return await mgr.delete(name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except QCValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/plugins/propose")
    async def propose_qc_plugin(body: QCProposeIn) -> Dict[str, Any]:
        mgr = _require_manager()
        try:
            return await mgr.propose(body.name, body.source_code, description=body.description)
        except QCValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/plugins/{name}/dry_run")
    async def dry_run_qc_plugin(name: str, body: QCDryRunIn) -> Dict[str, Any]:
        mgr = _require_manager()
        try:
            return await mgr.dry_run(name, body.sample_input)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/plugins/{name}/approve")
    async def approve_qc_plugin(name: str, body: QCApproveIn) -> Dict[str, Any]:
        mgr = _require_manager()
        try:
            return await mgr.approve(name, approved_by=body.approved_by)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except QCValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except StaleDryRunError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/plugins/{name}/disable")
    async def disable_qc_plugin(name: str) -> Dict[str, Any]:
        mgr = _require_manager()
        try:
            return await mgr.disable(name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/plugins/{name}/test_scene")
    async def test_qc_plugin_on_scene(name: str, body: QCTestSceneIn) -> Dict[str, Any]:
        """Test a single staging or production QC plugin on a real scene file (runs server or dispatches Maya job)."""
        mgr = _require_manager()
        status = mgr.get_plugin_status(name)
        if status is None:
            raise HTTPException(status_code=404, detail=f"QC plugin not found: {name}")
        engine = (
            mgr.production_engine()
            if status["stage"] == "production"
            else mgr.staging_engine()
        )
        rule = engine.get_rule(name) if engine else None
        if rule is None:
            raise HTTPException(status_code=400, detail=f"QC plugin '{name}' is not active in {status['stage']} realm")

        clean_scene = body.scenefile.strip().strip('"').strip("'").replace("\\", "/")
        if rule.target == "server":
            report = engine.run_server_rules(
                {
                    "scenefile": clean_scene,
                    "output": body.output.strip().strip('"').strip("'").replace("\\", "/"),
                    "seq": body.seq,
                    "shot": body.shot,
                },
                rule_names=[rule.name],
            )
            return {
                "target": "server",
                "stage": status["stage"],
                "report": report,
                "job_id": None,
            }

        # DCC rule: dispatch a single-rule qc_validate test job to Maya worker
        tasks = engine.build_dcc_tasks(
            scenefile=clean_scene,
            seq=body.seq,
            shot=body.shot,
            rule_names=[rule.name],
            auto_fix=body.auto_fix,
        )
        if not tasks:
            raise HTTPException(status_code=400, detail=f"Rule '{name}' produced no DCC check payload")
        job_id = store.create_job(
            kind="qc_validate",
            title=f"QC Test [{status['stage']}]: {rule.name} ({clean_scene.split('/')[-1]})",
            project=body.project,
            user=body.user,
            config={"source": f"qc_{status['stage']}_test", "test_rule": rule.name},
            tasks=tasks,
        )
        if ws_dispatch is not None:
            await ws_dispatch.dispatch_pending()
        return {
            "target": "dcc",
            "stage": status["stage"],
            "report": None,
            "job_id": job_id,
        }

    @router.post("/run")
    async def run_qc(body: QCRunIn) -> Dict[str, Any]:
        """Run approved production server-side QC rules and optionally dispatch DCC qc_validate tasks."""
        scenefile = body.scenefile
        output = body.output
        seq = body.seq
        shot = body.shot
        payload: Dict[str, Any] = {}

        if body.job_id:
            job = store.get_job(body.job_id)
            if job is None:
                raise HTTPException(status_code=404, detail=f"job not found: {body.job_id}")
            tasks = job.get("tasks") or []
            if tasks:
                t0 = tasks[0]
                payload = dict(t0.get("payload") or {})
                scenefile = scenefile or str(payload.get("scenefile") or "")
                seq = seq or str(payload.get("seq") or "")
                shot = shot or str(payload.get("shot") or "")
                res = t0.get("result") or {}
                output = output or str(res.get("output") or "")

        check_input = {
            "job_id": body.job_id,
            "scenefile": scenefile,
            "output": output,
            "seq": seq,
            "shot": shot,
            "payload": payload,
        }
        server_report = qc_engine.run_server_rules(check_input, rule_names=body.rule_names)

        dcc_job_id = None
        if body.include_dcc and scenefile:
            dcc_tasks = qc_engine.build_dcc_tasks(
                scenefile=scenefile,
                seq=seq,
                shot=shot,
                rule_names=body.rule_names,
                auto_fix=body.auto_fix,
            )
            if dcc_tasks:
                dcc_job_id = store.create_job(
                    kind="qc_validate",
                    title=f"QC: {seq}-{shot}" if (seq or shot) else f"QC: {scenefile.split('/')[-1]}",
                    project=body.project,
                    user=body.user,
                    config={"source": "qc_engine", "parent_job_id": body.job_id},
                    tasks=dcc_tasks,
                )
                if ws_dispatch is not None:
                    await ws_dispatch.dispatch_pending()

        return {
            "server_report": server_report,
            "dcc_job_id": dcc_job_id,
        }

    @router.get("/ai/status")
    def qc_ai_status() -> Dict[str, Any]:
        if qc_ai_generator is None:
            return {"configured": False, "mode": "unavailable", "base_url": "", "model": ""}
        return qc_ai_generator.status()

    @router.get("/ai/models")
    async def qc_ai_models(base_url: Optional[str] = None) -> Dict[str, Any]:
        if qc_ai_generator is None:
            return {"ok": False, "sso_required": False, "models": [], "default_model": "", "error": "unavailable"}
        return await qc_ai_generator.list_models(base_url=base_url)

    @router.post("/ai/chat")
    async def qc_ai_chat(body: QCAIChatIn) -> Dict[str, Any]:
        """Generate or iteratively improve a QC plugin from natural language, staging & dry-running it."""
        if qc_ai_generator is None:
            raise HTTPException(status_code=503, detail="QC AI generator provider is disabled")
        if not body.message.strip():
            raise HTTPException(status_code=400, detail="message cannot be empty")

        existing_source = None
        feedback_parts: List[str] = []
        editing_name = (body.editing_rule or "").strip() or None
        if editing_name and qc_engine.manager is not None:
            mgr = qc_engine.manager
            existing_source = mgr.read_source(editing_name)
            st = mgr.get_plugin_status(editing_name)
            if st is not None:
                if st.get("last_error"):
                    feedback_parts.append(f"- Plugin fiber error: {st['last_error']}")
                if st.get("last_dry_run"):
                    import json as _json
                    feedback_parts.append(f"- Last dry_run result: {_json.dumps(st['last_dry_run'])[:1200]}")

            # Include latest Maya / test job result for this rule if available
            test_job = store.get_job(body.test_job_id) if body.test_job_id else None
            if test_job is None:
                for j in store.list_jobs(limit=20):
                    if (j.get("config") or {}).get("test_rule") == editing_name:
                        test_job = j
                        break
            if test_job is not None:
                t0 = (test_job.get("tasks") or [{}])[0]
                if t0.get("error"):
                    feedback_parts.append(f"- Latest Maya test job ({test_job['id']}) error: {str(t0['error'])[:1200]}")
                elif isinstance(t0.get("result"), dict):
                    import json as _json
                    feedback_parts.append(
                        f"- Latest Maya test job ({test_job['id']}) result: "
                        f"{_json.dumps(t0['result'])[:1200]}"
                    )

        try:
            gen = await qc_ai_generator.generate(
                body.message,
                target=body.target,
                history=body.history,
                base_url=body.base_url,
                api_key=body.api_key,
                model=body.model,
                force_offline=body.force_offline,
                existing_rule_name=editing_name if existing_source else None,
                existing_source=existing_source,
                feedback_context="\n".join(feedback_parts) if feedback_parts else None,
            )
        except SSOAuthRequiredError as exc:
            raise HTTPException(
                status_code=401,
                detail={
                    "sso_required": True,
                    "auth_url": exc.auth_url,
                    "message": str(exc),
                },
            ) from exc
        except QCValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("AI QC generation request failed")
            detail = str(exc) or type(exc).__name__
            raise HTTPException(status_code=502, detail=f"LLM request failed: {detail}") from exc

        proposal = None
        dry_run_res = None
        if body.auto_propose and qc_engine.manager is not None:
            mgr = qc_engine.manager
            proposal = await mgr.propose(
                gen["name"],
                gen["source_code"],
                description=gen.get("description", ""),
            )
            if proposal.get("ok"):
                try:
                    dry_run_res = await mgr.dry_run(
                        gen["name"],
                        gen.get("sample_input") or {},
                    )
                except Exception as exc:
                    dry_run_res = {"passed": False, "error": str(exc)}

        return {
            "ok": True,
            "generated": gen,
            "proposal": proposal,
            "dry_run": dry_run_res,
        }

    ctx.on_dispose(http_app.include_router(router))
