"""YAML-file persistence for jobs, tasks and the worker registry.

One file per job (jobs/<job_id>.yml, tasks nested) plus workers.yml. Every
public method takes the store's RLock, reads, mutates and writes atomically
(.tmp + os.replace). Finalised jobs are moved to jobs/archive/ by the reaper.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from ruamel.yaml import YAML

logger = logging.getLogger(__name__)

_TERMINAL_TASK = ("done", "failed", "cancelled")
_TERMINAL_JOB = ("done", "failed", "cancelled")
_ID_RE = re.compile(r"^[\w\-]+$")


def _now() -> datetime:
    return datetime.now()


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _yaml() -> YAML:
    y = YAML(typ="safe")
    y.default_flow_style = False
    return y


def _load(path: Path) -> Optional[dict]:
    """Read a YAML mapping; None if missing or unparsable (never raises)."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = _yaml().load(f)
    except FileNotFoundError:
        return None
    except Exception:
        logger.exception("Skipping unreadable YAML file %s", path)
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        _yaml().dump(data, f)
    os.replace(tmp, path)


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.jobs_dir = self.data_dir / "jobs"
        self.archive_dir = self.jobs_dir / "archive"
        self.reports_dir = self.data_dir / "reports"
        self.workers_path = self.data_dir / "workers.yml"
        self._lock = threading.RLock()

    def init(self) -> None:
        with self._lock:
            self.jobs_dir.mkdir(parents=True, exist_ok=True)
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            self.reports_dir.mkdir(parents=True, exist_ok=True)

    # ---- internals -------------------------------------------------------
    def _job_path(self, job_id: str) -> Optional[Path]:
        if not isinstance(job_id, str) or not _ID_RE.match(job_id):
            return None
        return self.jobs_dir / f"{job_id}.yml"

    def _archive_path(self, job_id: str) -> Optional[Path]:
        path = self._job_path(job_id)
        return self.archive_dir / path.name if path else None

    def _read_job(self, job_id: str) -> Optional[dict]:
        path = self._job_path(job_id)
        return _load(path) if path else None

    def _save_job(self, job: dict) -> None:
        _write(self._job_path(job["id"]), job)

    def _iter_jobs(self, include_archive: bool = False):
        paths = sorted(self.jobs_dir.glob("*.yml"))
        if include_archive:
            paths += sorted(self.archive_dir.glob("*.yml"))
        for path in paths:
            job = _load(path)
            if job is not None and "id" in job and isinstance(job.get("tasks"), list):
                yield job

    def _find_task(self, task_id: str):
        job = self._read_job(task_id.rsplit("-", 1)[0])
        if job is None:
            return None, None
        for t in job["tasks"]:
            if t["id"] == task_id:
                return job, t
        return job, None

    def _load_workers(self) -> dict:
        data = _load(self.workers_path) or {}
        data.setdefault("workers", {})
        data.setdefault("spawning", {})
        return data

    # ---- jobs ------------------------------------------------------------
    def create_job(self, kind, title, project, user, config: dict, tasks: list) -> str:
        with self._lock:
            now = _now()
            job_id = now.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
            rows = []
            for idx, spec in enumerate(tasks):
                rows.append({
                    "id": f"{job_id}-{idx}",
                    "idx": idx,
                    "type": spec["type"],
                    "app_name": spec["app_name"],
                    "payload": dict(spec.get("payload") or {}),
                    "status": "pending",
                    "attempts": 0,
                    "max_attempts": int(spec.get("max_attempts", 2)),
                    "worker_pid": None,
                    "lease_until": None,
                    "heartbeat": None,
                    "started": None,
                    "finished": None,
                    "result": None,
                    "error": None,
                })
            self._save_job({
                "id": job_id,
                "kind": kind,
                "title": title,
                "project": project,
                "user": user,
                "config": dict(config or {}),
                "status": "pending",
                "created": _iso(now),
                "finished": None,
                "spawn_attempts": 0,
                "events": [],
                "tasks": rows,
            })
            return job_id

    def get_job(self, job_id: str) -> Optional[dict]:
        with self._lock:
            job = self._read_job(job_id)
            if job is None:
                path = self._archive_path(job_id)
                job = _load(path) if path else None
            return job

    def list_jobs(self, limit: int = 50, include_archive: bool = True) -> list:
        with self._lock:
            jobs = list(self._iter_jobs(include_archive))
        jobs.sort(key=lambda j: (str(j.get("created")), j["id"]), reverse=True)
        return jobs[:limit]

    def delete_job(self, job_id: str) -> None:
        with self._lock:
            for path in (self._job_path(job_id), self._archive_path(job_id)):
                if path is not None and path.exists():
                    path.unlink()

    def archive_job(self, job_id: str) -> bool:
        with self._lock:
            job = self._read_job(job_id)
            if job is None or job.get("status") not in _TERMINAL_JOB:
                return False
            if any(t.get("status") == "running" for t in job["tasks"]):
                return False
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            os.replace(self._job_path(job_id), self._archive_path(job_id))
            return True

    def cancel_job(self, job_id: str) -> None:
        with self._lock:
            job = self._read_job(job_id)
            if job is None or job.get("status") in _TERMINAL_JOB:
                return
            now = _iso(_now())
            for t in job["tasks"]:
                if t["status"] == "pending":
                    t["status"] = "cancelled"
                    t["finished"] = now
            job["status"] = "cancelled"
            if job["finished"] is None:
                job["finished"] = now
            self._save_job(job)

    def fail_job(self, job_id: str, error: str) -> None:
        with self._lock:
            job = self._read_job(job_id)
            if job is None:
                return
            now = _iso(_now())
            for t in job["tasks"]:
                if t["status"] == "pending":
                    t.update(status="failed", finished=now, error=error)
            job["status"] = "failed"
            if job["finished"] is None:
                job["finished"] = now
            job["events"].append({"ts": now, "task_id": None, "type": "job_failed", "data": {"error": error}})
            self._save_job(job)

    def retry_failed(self, job_id: str) -> int:
        with self._lock:
            archived = False
            job = self._read_job(job_id)
            if job is None:
                path = self._archive_path(job_id)
                job = _load(path) if path else None
                archived = job is not None
            if job is None:
                return 0
            n = 0
            for t in job["tasks"]:
                if t["status"] == "failed":
                    t.update(status="pending", attempts=0, worker_pid=None, lease_until=None,
                             heartbeat=None, started=None, finished=None, result=None, error=None)
                    n += 1
            if n:
                job["status"] = "running" if any(t["status"] == "running" for t in job["tasks"]) else "pending"
                job["finished"] = None
                job["spawn_attempts"] = 0
                job["events"].append({"ts": _iso(_now()), "task_id": None, "type": "retried",
                                      "data": {"reset": n}})
                self._save_job(job)
                if archived:
                    self._archive_path(job_id).unlink()
            return n

    def finish_job_if_complete(self, job_id: str) -> Optional[str]:
        with self._lock:
            job = self._read_job(job_id)
            if job is None:
                return None
            statuses = [t["status"] for t in job["tasks"]]
            if any(s not in _TERMINAL_TASK for s in statuses):
                return None
            if job["status"] == "cancelled":
                final = "cancelled"
            elif "failed" in statuses:
                final = "failed"
            elif statuses and all(s == "cancelled" for s in statuses):
                final = "cancelled"
            else:
                final = "done"
            job["status"] = final
            if job["finished"] is None:
                job["finished"] = _iso(_now())
            self._save_job(job)
            return final

    def add_event(self, job_id: str, task_id, type: str, data) -> None:
        with self._lock:
            job = self._read_job(job_id)
            if job is None:
                return
            job["events"].append({"ts": _iso(_now()), "task_id": task_id, "type": type, "data": data})
            self._save_job(job)

    def bump_spawn_attempts(self, job_id: str) -> int:
        with self._lock:
            job = self._read_job(job_id)
            if job is None:
                return 0
            job["spawn_attempts"] = int(job.get("spawn_attempts") or 0) + 1
            self._save_job(job)
            return job["spawn_attempts"]

    # ---- tasks -----------------------------------------------------------
    def claim(self, app_name: str, worker_pid: int, lease_minutes: float) -> Optional[dict]:
        with self._lock:
            for job in self._iter_jobs():
                if job.get("status") in _TERMINAL_JOB:
                    continue
                for t in job["tasks"]:
                    if t["status"] == "pending" and t["app_name"] == app_name:
                        now = _now()
                        t.update(status="running", attempts=t["attempts"] + 1, worker_pid=worker_pid,
                                 lease_until=_iso(now + timedelta(minutes=lease_minutes)),
                                 heartbeat=_iso(now), started=_iso(now), finished=None, error=None)
                        job["status"] = "running"
                        self._save_job(job)
                        return t
            return None

    def heartbeat(self, task_id: str, worker_pid: int, lease_minutes: float) -> bool:
        with self._lock:
            job, t = self._find_task(task_id)
            if t is None or t["status"] != "running" or t["worker_pid"] != worker_pid:
                return False
            now = _now()
            t["heartbeat"] = _iso(now)
            t["lease_until"] = _iso(now + timedelta(minutes=lease_minutes))
            self._save_job(job)
            return True

    def complete(self, task_id: str, ok: bool, result: Optional[dict], error: Optional[str]) -> None:
        with self._lock:
            job, t = self._find_task(task_id)
            if t is None:
                return
            t["status"] = "done" if ok else "failed"
            t["result"] = result
            t["error"] = error
            t["finished"] = _iso(_now())
            t["lease_until"] = None
            self._save_job(job)

    def requeue_dead(self, now: datetime, alive: Callable[[int], bool]) -> list:
        touched = []
        with self._lock:
            for job in self._iter_jobs():
                if job.get("status") in ("done", "failed"):
                    continue
                cancelled = job.get("status") == "cancelled"
                changed = False
                for t in job["tasks"]:
                    if t["status"] != "running":
                        continue
                    lease = t.get("lease_until")
                    expired = bool(lease) and datetime.fromisoformat(lease) <= now
                    dead = t["worker_pid"] is None or not alive(t["worker_pid"])
                    if not (expired or dead):
                        continue
                    if cancelled:
                        t.update(status="cancelled", finished=_iso(now), lease_until=None)
                    elif t["attempts"] >= t["max_attempts"]:
                        t.update(status="failed", finished=_iso(now), lease_until=None,
                                 error=f"worker died {t['attempts']} times")
                    else:
                        t.update(status="pending", worker_pid=None, lease_until=None,
                                 heartbeat=None, started=None)
                    touched.append(dict(t))
                    changed = True
                if changed:
                    statuses = [t["status"] for t in job["tasks"]]
                    if not cancelled and "running" not in statuses and "pending" in statuses:
                        job["status"] = "pending"
                    self._save_job(job)
        return touched

    def done_count_for_pid(self, pid: int) -> int:
        with self._lock:
            return sum(1 for job in self._iter_jobs() for t in job["tasks"]
                       if t["status"] == "done" and t["worker_pid"] == pid)

    # ---- workers ---------------------------------------------------------
    def register_worker(self, pid: int, app_name: str, metadata: dict) -> None:
        with self._lock:
            data = self._load_workers()
            now = _iso(_now())
            key = str(pid)
            prev = data["workers"].get(key) or {}
            data["workers"][key] = {
                "app_name": app_name,
                "status": "idle",
                "metadata": dict(metadata or {}),
                "registered": now,
                "last_seen": now,
                "launched_by_job": (data["spawning"].get(app_name) or {}).get("job_id")
                or prev.get("launched_by_job"),
            }
            _write(self.workers_path, data)

    def touch_worker(self, pid: int) -> None:
        with self._lock:
            data = self._load_workers()
            key = str(pid)
            if key in data["workers"]:
                data["workers"][key]["last_seen"] = _iso(_now())
                _write(self.workers_path, data)

    def workers(self, app_name: str) -> list:
        with self._lock:
            data = self._load_workers()
        return [{"pid": int(k), **w} for k, w in data["workers"].items() if w.get("app_name") == app_name]

    def list_all_workers(self) -> list:
        with self._lock:
            data = self._load_workers()
        return [
            {"pid": int(k), **w}
            for k, w in data.get("workers", {}).items()
        ]

    def set_spawning(self, app_name: str, job_id: str) -> None:
        with self._lock:
            data = self._load_workers()
            data["spawning"][app_name] = {"job_id": job_id, "since": _iso(_now())}
            _write(self.workers_path, data)

    def clear_spawning(self, app_name: str) -> None:
        with self._lock:
            data = self._load_workers()
            if data["spawning"].pop(app_name, None) is not None:
                _write(self.workers_path, data)