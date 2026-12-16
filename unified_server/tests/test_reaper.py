"""Test the Reaper — crash recovery, spawn gate, and job lifecycle."""
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings
from store import Store
from reaper import Reaper


def _make_settings():
    s = Settings()
    s.reaper_sec = 1
    s.spawn_attempts_max = 3
    s.spawn_wait_min = 10
    s.stall_notify_min = 60
    s.lease_min = 15
    return s


def _make_store():
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="test_reaper_"))
    s = Store(tmp)
    s.init()
    return s, tmp


def test_requeue_dead_task():
    """Reaper should reset a running task to pending if worker died."""
    settings = _make_settings()
    store, tmp = _make_store()

    try:
        # Create a job with one running task
        store.create_job("playblast", "Test", "proj", "user", {},
                         [{"type": "playblast", "app_name": "Maya", "payload": {},
                           "max_attempts": 2}])
        # Manually set it as running with a dead PID
        with store._lock:
            for job in store._iter_jobs():
                for t in job["tasks"]:
                    t["status"] = "running"
                    t["worker_pid"] = 99999  # dead PID
                    t["lease_until"] = (datetime.now() - timedelta(minutes=20)).isoformat()
                    t["attempts"] = 1
                store._save_job(job)

        # Reaper with always-dead alive check
        reaper = Reaper(settings, store, alive=lambda pid: False, spawn=lambda *a, **kw: None,
                        toast=lambda *a, **kw: None, now=datetime.now)
        reaper._requeue_dead()

        # Task should be back to pending
        jobs = store.list_jobs(limit=1)
        task = jobs[0]["tasks"][0]
        print(f"  Task status after requeue: {task['status']}")
        assert task["status"] == "pending", f"Expected pending, got {task['status']}"
        print("  PASS: dead task requeued to pending")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_max_attempts_fails_job():
    """Reaper should fail a task after max_attempts."""
    settings = _make_settings()
    store, tmp = _make_store()

    try:
        store.create_job("playblast", "Test", "proj", "user", {},
                         [{"type": "playblast", "app_name": "Maya", "payload": {},
                           "max_attempts": 2}])
        with store._lock:
            for job in store._iter_jobs():
                for t in job["tasks"]:
                    t["status"] = "running"
                    t["worker_pid"] = 99999
                    t["lease_until"] = (datetime.now() - timedelta(minutes=20)).isoformat()
                    t["attempts"] = 2  # already at max
                store._save_job(job)

        reaper = Reaper(settings, store, alive=lambda pid: False, spawn=lambda *a, **kw: None,
                        toast=lambda *a, **kw: None, now=datetime.now)
        reaper._requeue_dead()

        jobs = store.list_jobs(limit=1)
        task = jobs[0]["tasks"][0]
        print(f"  Task status after requeue (max attempts): {task['status']}")
        assert task["status"] == "failed", f"Expected failed, got {task['status']}"
        print("  PASS: task at max attempts marked failed")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_spawn_gate_skips_when_worker_alive():
    """Spawn gate should NOT spawn if a worker is alive."""
    settings = _make_settings()
    store, tmp = _make_store()

    try:
        store.create_job("playblast", "Test", "proj", "user", {},
                         [{"type": "playblast", "app_name": "Maya", "payload": {},
                           "max_attempts": 2}])
        # Register a Maya worker — Reaper checks store.workers()
        store.register_worker(12345, "Maya", {})

        spawn_mock = MagicMock(return_value=12345)
        reaper = Reaper(settings, store, alive=lambda pid: True,  # worker IS alive
                        spawn=spawn_mock, toast=lambda *a, **kw: None, now=datetime.now)

        jobs = store.list_jobs(limit=10, include_archive=False)
        active = [j for j in jobs if j.get("status") not in ("done", "failed", "cancelled")]
        reaper._spawn_gate(active)

        spawn_mock.assert_not_called()
        print("  PASS: spawn skipped when worker is alive")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_spawn_gate_calls_spawn_when_no_worker():
    """Spawn gate should call spawn when no worker is alive."""
    settings = _make_settings()
    store, tmp = _make_store()

    try:
        store.create_job("playblast", "Test", "proj", "user", {},
                         [{"type": "playblast", "app_name": "Maya", "payload": {},
                           "max_attempts": 2}])

        spawn_mock = MagicMock(return_value=12345)  # fake PID
        reaper = Reaper(settings, store, alive=lambda pid: False,  # no worker alive
                        spawn=spawn_mock, toast=lambda *a, **kw: None, now=datetime.now)

        jobs = store.list_jobs(limit=10, include_archive=False)
        active = [j for j in jobs if j.get("status") not in ("done", "failed", "cancelled")]
        reaper._spawn_gate(active)

        spawn_mock.assert_called_once()
        print(f"  Spawn called with: {spawn_mock.call_args}")
        print("  PASS: spawn triggered when no worker alive")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_no_spawn_env_var():
    """UNIFIED_NO_SPAWN=1 should prevent spawn."""
    settings = _make_settings()
    store, tmp = _make_store()

    os.environ["UNIFIED_NO_SPAWN"] = "1"
    try:
        store.create_job("playblast", "Test", "proj", "user", {},
                         [{"type": "playblast", "app_name": "Maya", "payload": {},
                           "max_attempts": 2}])

        spawn_mock = MagicMock()
        reaper = Reaper(settings, store, alive=lambda pid: False, spawn=spawn_mock,
                        toast=lambda *a, **kw: None, now=datetime.now)

        jobs = store.list_jobs(limit=10, include_archive=False)
        active = [j for j in jobs if j.get("status") not in ("done", "failed", "cancelled")]
        reaper._spawn_gate(active)

        spawn_mock.assert_not_called()
        print("  PASS: UNIFIED_NO_SPAWN=1 prevents spawn")
    finally:
        del os.environ["UNIFIED_NO_SPAWN"]
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_spawn_fail_cap():
    """After spawn_attempts_max failures, job should be failed."""
    settings = _make_settings()
    settings.spawn_attempts_max = 2
    store, tmp = _make_store()

    try:
        store.create_job("playblast", "Test", "proj", "user", {},
                         [{"type": "playblast", "app_name": "Maya", "payload": {},
                           "max_attempts": 2}])

        # Mock spawn that raises
        spawn_mock = MagicMock(side_effect=RuntimeError("VsRunner not found"))

        reaper = Reaper(settings, store, alive=lambda pid: False, spawn=spawn_mock,
                        toast=lambda *a, **kw: None, now=datetime.now)

        # Run two ticks — should hit spawn cap on second
        for _ in range(2):
            jobs = store.list_jobs(limit=10, include_archive=False)
            active = [j for j in jobs if j.get("status") not in ("done", "failed", "cancelled")]
            reaper._spawn_gate(active)

        # On third tick, should fail the job
        jobs = store.list_jobs(limit=10, include_archive=False)
        active = [j for j in jobs if j.get("status") not in ("done", "failed", "cancelled")]
        reaper._spawn_gate(active)

        job = store.list_jobs(limit=1)[0]
        print(f"  Job status after spawn cap: {job['status']}")
        assert job["status"] == "failed", f"Expected failed, got {job['status']}"
        assert "Maya could not start" in str(job["tasks"][0].get("error", ""))
        print("  PASS: job failed after spawn cap reached")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_clear_stale_spawning_when_job_deleted():
    """Stale spawning lock for a deleted/inactive job must clear immediately so new jobs can spawn."""
    settings = _make_settings()
    store, tmp = _make_store()
    try:
        # Simulate an old spawning lock left behind by a deleted job
        store.set_spawning("Maya", "20261214_181110_deleted")
        # Create a brand new pending job
        store.create_job("playblast", "New Job", "ARK", "user", {},
                         [{"type": "playblast", "app_name": "Maya", "payload": {}, "max_attempts": 2}])

        spawn_mock = MagicMock(return_value=55555)
        reaper = Reaper(settings, store, alive=lambda pid: False, spawn=spawn_mock,
                        toast=lambda *a, **kw: None, now=datetime.now)
        reaper.tick()

        spawn_mock.assert_called_once()
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    print("=== Reaper Tests ===\n")
    test_requeue_dead_task()
    test_max_attempts_fails_job()
    test_spawn_gate_skips_when_worker_alive()
    test_spawn_gate_calls_spawn_when_no_worker()
    test_no_spawn_env_var()
    test_spawn_fail_cap()
    print("\nAll reaper tests passed.")