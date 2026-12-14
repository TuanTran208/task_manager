"""Test YAML store — job CRUD, task lifecycle, worker registration."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from store import Store


def _make_store():
    tmp = Path(tempfile.mkdtemp(prefix="test_store_"))
    s = Store(tmp)
    s.init()
    return s, tmp


def test_create_and_get_job():
    store, tmp = _make_store()
    try:
        jid = store.create_job("playblast", "Test Job", "proj", "user", {},
                               [{"type": "playblast", "app_name": "Maya",
                                 "payload": {"seq": "sq010", "shot": "sh020"}}])
        job = store.get_job(jid)
        assert job is not None
        assert job["title"] == "Test Job"
        assert job["kind"] == "playblast"
        assert len(job["tasks"]) == 1
        assert job["tasks"][0]["status"] == "pending"
        print(f"  Created job: {jid}")
        print("  PASS: job created and retrieved")
    finally:
        import shutil; shutil.rmtree(tmp, ignore_errors=True)


def test_claim_and_complete():
    store, tmp = _make_store()
    try:
        jid = store.create_job("playblast", "Test", "proj", "user", {},
                               [{"type": "playblast", "app_name": "Maya", "payload": {}}])
        task = store.claim("Maya", 12345, 15)
        assert task is not None
        assert task["status"] == "running"
        assert task["worker_pid"] == 12345
        print(f"  Claimed task: {task['id']} (pid=12345)")

        store.complete(task["id"], True, {"output": "C:/out.mp4"}, None)
        job = store.get_job(jid)
        t = job["tasks"][0]
        assert t["status"] == "done"
        assert t["result"]["output"] == "C:/out.mp4"
        print("  PASS: claim → complete cycle works")
    finally:
        import shutil; shutil.rmtree(tmp, ignore_errors=True)


def test_retry_failed():
    store, tmp = _make_store()
    try:
        jid = store.create_job("playblast", "Test", "proj", "user", {},
                               [{"type": "playblast", "app_name": "Maya", "payload": {}}])
        task = store.claim("Maya", 12345, 15)
        store.complete(task["id"], False, None, "Something crashed")

        job = store.get_job(jid)
        assert job["tasks"][0]["status"] == "failed"

        n = store.retry_failed(jid)
        assert n == 1
        job = store.get_job(jid)
        assert job["tasks"][0]["status"] == "pending"
        print("  PASS: retry_failed resets failed → pending")
    finally:
        import shutil; shutil.rmtree(tmp, ignore_errors=True)


def test_worker_registration():
    store, tmp = _make_store()
    try:
        store.register_worker(12345, "Maya", {"version": "2024"})
        workers = store.list_all_workers()
        assert len(workers) == 1
        w = workers[0]
        assert w["pid"] == 12345
        assert w["app_name"] == "Maya"
        print(f"  Registered worker: pid={w['pid']} app={w['app_name']} last_seen={w['last_seen']}")

        # touch_worker should update last_seen
        import time
        time.sleep(0.1)
        store.touch_worker(12345)
        workers2 = store.list_all_workers()
        assert workers2[0]["last_seen"] != workers[0]["last_seen"], "last_seen should update"
        print("  PASS: worker registration and touch_worker works")
    finally:
        import shutil; shutil.rmtree(tmp, ignore_errors=True)


def test_yaml_pid_key_roundtrip():
    """Verify the fix: YAML writes string keys, reads back as int."""
    store, tmp = _make_store()
    try:
        store.register_worker(12345, "Maya", {})
        # Read back — pid should be int
        workers = store.list_all_workers()
        assert isinstance(workers[0]["pid"], int), f"Expected int, got {type(workers[0]['pid'])}"

        # touch_worker should find it
        store.touch_worker(12345)
        w = store.list_all_workers()[0]
        assert w["pid"] == 12345
        print("  PASS: YAML pid key roundtrip (int → str → int)")
    finally:
        import shutil; shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    print("=== Store Tests ===\n")
    test_create_and_get_job()
    test_claim_and_complete()
    test_retry_failed()
    test_worker_registration()
    test_yaml_pid_key_roundtrip()
    print("\nAll store tests passed.")