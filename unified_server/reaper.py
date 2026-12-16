"""Crash recovery loop: requeue dead tasks, (re)launch Maya, notify the artist."""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
from datetime import datetime, timedelta
from typing import Callable, Optional

import liveness
import notify
import spawner
from config import Settings
from store import Store

logger = logging.getLogger(__name__)

_TERMINAL_JOB = ("done", "failed", "cancelled")
_CAP_ERROR = "Maya could not start"


def _parse(ts) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts))
    except ValueError:
        return None


def _shot(task: dict) -> str:
    payload = task.get("payload") or {}
    return f"{payload.get('seq', '')}-{payload.get('shot', '')}"


def _job_id_of(task: dict) -> str:
    return task["id"].rsplit("-", 1)[0]


class Reaper:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        alive: Callable = liveness.pid_alive,
        spawn: Callable = spawner.spawn_maya,
        toast: Callable = notify.toast,
        now: Callable[[], datetime] = datetime.now,
    ):
        self.settings = settings
        self.store = store
        self.alive = alive
        self.spawn = spawn
        self.toast = toast
        try:
            params = inspect.signature(toast).parameters
            self._toast_takes_url = "url" in params or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            self._toast_takes_url = False
        self.now = now

    def startup(self) -> None:
        self._requeue_dead()
        self._clear_stale_spawning()

    def tick(self) -> None:
        self._requeue_dead()
        self._clear_stale_spawning()
        live = self._live_jobs()
        active = [j for j in live if j.get("status") not in _TERMINAL_JOB]
        self._spawn_gate(active)
        self._stall_checks(active)
        self._finish_jobs(live)

    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Reaper tick failed")
            await asyncio.sleep(self.settings.reaper_sec)

    def _toast(self, title: str, body: str, report_path=None, url=None) -> None:
        extra = {"url": url} if url and self._toast_takes_url else {}
        try:
            self.toast(title, body, report_path=report_path, **extra)
        except Exception:
            logger.exception("Toast failed: %s", title)

    def _live_jobs(self) -> list:
        jobs = self.store.list_jobs(limit=1_000_000, include_archive=False)
        jobs.reverse()
        return jobs

    def _spawning(self) -> dict:
        with self.store._lock:
            return dict(self.store._load_workers()["spawning"])

    def _alive_workers(self, app_name: str) -> list:
        return [w for w in self.store.workers(app_name) if self.alive(w["pid"])]

    def _report_path(self, job_id: str):
        return self.settings.report_dir / f"{job_id}.txt"

    @staticmethod
    def _effective_spawn_attempts(job: dict) -> int:
        marks = [_parse(t.get("started")) for t in job["tasks"]]
        marks += [_parse(ev.get("ts")) for ev in job.get("events") or []
                  if ev.get("type") in ("requeued", "retried")]
        marks = [m for m in marks if m is not None]
        progress = max(marks) if marks else None
        return sum(
            1 for ev in job.get("events") or []
            if ev.get("type") in ("spawn_started", "spawn_failed")
            and (progress is None or (_parse(ev.get("ts")) or datetime.min) > progress)
        )

    @staticmethod
    def _has_event(job: dict, type: str, task_id=None) -> bool:
        return any(ev.get("type") == type and ev.get("task_id") == task_id
                   for ev in job.get("events") or [])

    def _requeue_dead(self) -> None:
        for t in self.store.requeue_dead(self.now(), self.alive):
            job_id = _job_id_of(t)
            self.store.add_event(job_id, t["id"], "requeued", {"status": t["status"], "attempts": t["attempts"]})
            title = f"Maya crashed on {_shot(t)}"
            if t["status"] == "pending":
                self._toast(title, f"restarting (attempt {t['attempts'] + 1} of {t['max_attempts']})")
            elif t["status"] == "failed":
                self._toast(title, f"giving up after {t['max_attempts']} attempts")

    def _clear_stale_spawning(self) -> None:
        now = self.now()
        wait = timedelta(minutes=self.settings.spawn_wait_min)
        live_active_ids = {
            j["id"]
            for j in self._live_jobs()
            if j.get("status") not in _TERMINAL_JOB
        }
        for app_name, row in self._spawning().items():
            row = row or {}
            since = _parse(row.get("since"))
            job_id = row.get("job_id")
            registered_since = [
                w for w in self.store.workers(app_name)
                if since is None or (_parse(w.get("registered")) or datetime.min) >= since
            ]
            if registered_since:
                self.store.clear_spawning(app_name)
                continue
            if job_id and job_id not in live_active_ids:
                logger.info(
                    "Clearing stale spawn lock for %s (job %s is no longer active)",
                    app_name,
                    job_id,
                )
                self.store.clear_spawning(app_name)
                continue
            if since is None or now - since > wait:
                logger.warning("Spawn of %s for job %s timed out; clearing", app_name, job_id)
                self.store.clear_spawning(app_name)

    def _spawn_gate(self, active: list) -> None:
        # Honour UNIFIED_NO_SPAWN=1 for testing without a real Maya/VsRunner
        if os.environ.get("UNIFIED_NO_SPAWN") == "1":
            logger.info("spawn_gate: UNIFIED_NO_SPAWN=1, skipping all spawns")
            return

        spawning = self._spawning()
        alive_cache: dict = {}
        for job in active:
            apps = []
            for t in job["tasks"]:
                if t["status"] == "pending" and t["app_name"] not in apps:
                    apps.append(t["app_name"])
            for app_name in apps:
                if app_name not in alive_cache:
                    alive_workers = self._alive_workers(app_name)
                    alive_cache[app_name] = bool(alive_workers)
                    logger.info("spawn_gate: job=%s app=%s alive_workers=%s spawning=%s",
                                job["id"], app_name, len(alive_workers), app_name in spawning)
                if alive_cache[app_name] or app_name in spawning:
                    continue
                if self._effective_spawn_attempts(job) >= self.settings.spawn_attempts_max:
                    self._fail_spawn_cap(job["id"])
                    job["status"] = "failed"
                    break
                self._do_spawn(job, app_name)
                spawning[app_name] = {"job_id": job["id"]}

    def _do_spawn(self, job: dict, app_name: str) -> None:
        job_id = job["id"]
        attempt = self.store.bump_spawn_attempts(job_id)
        env = (job.get("config") or {}).get("_env") or {}
        try:
            pid = self.spawn(self.settings, job_id, {},
                             project=job.get("project") or None, vsmaya=env.get("VSMAYA") or None)
        except Exception as exc:
            logger.exception("Spawning %s for job %s failed", app_name, job_id)
            self.store.add_event(job_id, None, "spawn_failed",
                                 {"app": app_name, "attempt": attempt, "error": str(exc)})
            return
        self.store.set_spawning(app_name, job_id)
        self.store.add_event(job_id, None, "spawn_started",
                             {"app": app_name, "pid": pid, "attempt": attempt})

    def _fail_spawn_cap(self, job_id: str) -> None:
        self.store.fail_job(job_id, _CAP_ERROR)
        job = self.store.get_job(job_id)
        report = None
        try:
            report = notify.write_report(job, self._report_path(job_id))
        except Exception:
            logger.exception("Writing report for job %s failed", job_id)
        self._toast(_CAP_ERROR, f"{job.get('title') or job_id}: gave up after "
                    f"{self.settings.spawn_attempts_max} launch attempts", report_path=report)

    def _stall_checks(self, active: list) -> None:
        now = self.now()
        limit = timedelta(minutes=self.settings.stall_notify_min)
        minutes = self.settings.stall_notify_min
        for job in active:
            running = [t for t in job["tasks"] if t["status"] == "running"]
            for t in running:
                started = _parse(t.get("started"))
                if started is None or now - started <= limit:
                    continue
                if self._has_event(job, "stall_notified", t["id"]):
                    continue
                self._toast(f"Maya stalled on {_shot(t)}",
                            f"no progress: running for {minutes} min with no result")
                self.store.add_event(job["id"], t["id"], "stall_notified", {})

            if running:
                continue
            pending_apps = {t["app_name"] for t in job["tasks"] if t["status"] == "pending"}
            for app_name in sorted(pending_apps):
                workers = self._alive_workers(app_name)
                if not workers:
                    continue
                w = max(workers, key=lambda w: str(w.get("registered")))
                last_activity = max(
                    [d for d in (_parse(w.get("registered")),
                                 *(_parse(t.get("started")) for t in job["tasks"]),
                                 *(_parse(t.get("finished")) for t in job["tasks"])) if d is not None],
                    default=None,
                )
                if last_activity is None or now - last_activity <= limit:
                    continue
                if self._has_event(job, "idle_notified"):
                    continue
                self._toast(f"{app_name} is idle", f"{app_name} is up but has not picked up work "
                            f"for {minutes} minutes")
                self.store.add_event(job["id"], None, "idle_notified", {"pid": w["pid"]})
                break

    def _finish_jobs(self, live: list) -> None:
        for job in live:
            if job.get("status") in _TERMINAL_JOB:
                self.store.archive_job(job["id"])
                continue
            status = self.store.finish_job_if_complete(job["id"])
            if status not in ("done", "failed"):
                if status is not None:
                    self.store.archive_job(job["id"])
                continue
            final = self.store.get_job(job["id"])
            report = None
            try:
                report = notify.write_report(final, self._report_path(job["id"]))
            except Exception:
                logger.exception("Writing report for job %s failed", job["id"])
            title, body = notify.job_summary(final)
            self._toast(title, body, report_path=report,
                        url=f"http://{self.settings.host}:{self.settings.port}/ui")
            self.store.archive_job(job["id"])