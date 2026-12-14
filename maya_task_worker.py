"""Maya task worker — standalone, drop anywhere. No Prism imports needed.

This is what runs inside Maya to poll the unified task server, claim playblast
jobs, and execute them on Maya's main thread.

HOW TO USE
==========
Option A — Run once in Maya Script Editor (Python tab):
    exec(open(r"D:\path\to\maya_task_worker.py").read())

Option B — Auto-start via Prism hook:
    Place this file in your Prism startup scripts directory, then add to userSetup.py:
        import maya_task_worker
        maya_task_worker.start()

WHAT IT DOES
============
1. Registers this Maya instance with the task server via POST /workers/register
2. Polls POST /tasks/claim every 5 seconds for pending tasks
3. When a task arrives, runs the matching handler on Maya's main thread
4. Heartbeats while running, then reports success/failure via POST /tasks/{id}/complete
"""
from __future__ import print_function

import json
import os
import sys
import threading
import time
import traceback

# ---- Python 2/3 compatible urllib ----
try:
    import urllib.request as _request
    import urllib.error as _error
except ImportError:
    import urllib2 as _request  # Maya 2020-2022
    import urllib2 as _error

# ---- Maya imports (lazy — only on main thread) ----
_maya = None


def _get_maya():
    global _maya
    if _maya is None:
        import maya.cmds as cmds
        import maya.utils as utils
        _maya = (cmds, utils)
    return _maya


# ---- Configuration ----
DEFAULT_URL = "http://127.0.0.1:4100"
HEARTBEAT_SEC = 60
POLL_SEC = 5

# ---- Task handlers — register your own here ----
HANDLERS = {}


def handler(task_type):
    """Decorator: register fn(payload, ctx) -> dict as handler for task_type."""
    def deco(fn):
        HANDLERS[task_type] = fn
        return fn
    return deco


@handler("playblast")
def _handle_playblast(payload, ctx):
    """Example playblast handler — customize for your studio."""
    scene = payload.get("scenefile", "")
    seq = payload.get("seq", "")
    shot = payload.get("shot", "")
    print("  [playblast] {}  {}-{}  {}".format(scene, seq, shot,
          payload.get("expected_output_dir", "")))

    # TODO: run your actual playblast logic here
    # e.g. import your_studio_playblast; your_studio_playblast.run(scene, seq, shot)

    return {"output": "", "status": "skipped"}  # placeholder


@handler("fbx_export")
def _handle_fbx_export(payload, ctx):
    scene = payload.get("scenefile", "")
    out = payload.get("output_path", "")
    print("  [fbx_export] {} -> {}".format(scene, out))
    return {"output": out, "status": "skipped"}


@handler("python_script")
def _handle_python_script(payload, ctx):
    script = payload.get("script_path", "")
    args = json.loads(payload.get("args_json", "{}"))
    print("  [python_script] {} args={}".format(script, args))
    return {"output": "", "status": "skipped"}


# ---- HTTP helpers ----
def _url(path=""):
    base = os.environ.get("PRISM_TASK_SERVICE_URL", DEFAULT_URL).rstrip("/")
    return base + path


def _post(path, body=None):
    data = json.dumps(body or {}).encode("utf-8") if body is not None else b"{}"
    req = _request.Request(_url(path), data=data,
                           headers={"Content-Type": "application/json"})
    req.get_method = lambda: "POST"
    try:
        resp = _request.urlopen(req, timeout=30)
        if resp.getcode() == 204:
            return None
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else None
    except _error.HTTPError as e:
        if e.code == 204:
            return None
        raise


# ---- Worker logic ----
class MayaWorker:
    def __init__(self, app_name="Maya"):
        self.app_name = app_name
        self.pid = os.getpid()
        self._stop = threading.Event()
        self._thread = None

    # -- API calls --
    def register(self):
        return _post("/workers/register", {
            "pid": self.pid, "app_name": self.app_name,
            "metadata": {
                "maya_version": os.environ.get("VSMAYA", ""),
                "project": os.environ.get("VSPROJECT", ""),
            },
        })

    def claim(self):
        return _post("/tasks/claim", {"pid": self.pid, "app_name": self.app_name})

    def heartbeat(self, task_id):
        return _post("/tasks/{}/heartbeat".format(task_id), {"pid": self.pid})

    def complete(self, task_id, ok, result, error):
        return _post("/tasks/{}/complete".format(task_id),
                     {"ok": ok, "result": result, "error": error})

    # -- Main loop --
    def _run(self):
        registered = False
        while not self._stop.is_set():
            try:
                if not registered:
                    self.register()
                    registered = True
                    print("[worker] Registered Maya PID={} at {}".format(
                        self.pid, _url()))

                task = self.claim()
                if task is None:
                    time.sleep(POLL_SEC)
                    continue

                task_id = task["id"]
                task_type = task.get("type", "?")
                payload = task.get("payload") or {}
                print("\n[worker] CLAIMED {} ({})  seq={} shot={}  scene={}".format(
                    task_id, task_type,
                    payload.get("seq", ""), payload.get("shot", ""),
                    payload.get("scenefile", "")))

                # Run on Maya's main thread
                ok, result, error = self._execute_on_main(task)

                # Report
                self.complete(task_id, ok, result, error)
                status = "DONE" if ok else "FAIL"
                print("[worker] {} {}  result={}  error={}".format(
                    status, task_id, result, error))

                # Check if should quit (worker recycling)
                if task.get("quit_after"):
                    print("[worker] quit_after set — shutting down Maya")
                    self.stop()
                    cmds, _ = _get_maya()
                    cmds.quit(force=True)
                    return

            except (_error.URLError, OSError) as e:
                print("[worker] Server unreachable ({}): retrying in {}s...".format(e, POLL_SEC))
                registered = False
                time.sleep(POLL_SEC)
            except Exception as e:
                print("[worker] Loop error: {}".format(e))
                traceback.print_exc()
                time.sleep(POLL_SEC)

    def _execute_on_main(self, task):
        """Run the task handler on Maya's main thread, with heartbeat."""
        task_id = task["id"]
        task_type = task.get("type", "?")
        payload = task.get("payload") or {}

        # Start heartbeat thread
        hb_stop = threading.Event()

        def _heartbeat_loop():
            while not hb_stop.is_set():
                try:
                    self.heartbeat(task_id)
                except Exception:
                    pass
                hb_stop.wait(HEARTBEAT_SEC)

        hb_thread = threading.Thread(target=_heartbeat_loop, daemon=True)
        hb_thread.start()

        try:
            cmds, utils = _get_maya()
            fn = HANDLERS.get(task_type)
            if fn is None:
                raise LookupError("No handler for task type '{}'".format(task_type))

            # Execute on Maya's main thread
            result = utils.executeInMainThreadWithResult(fn, payload, None)
            return True, result if result else {}, None
        except Exception:
            return False, None, traceback.format_exc()
        finally:
            hb_stop.set()
            hb_thread.join(timeout=5)

    # -- Public API --
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="MayaTaskWorker", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()


# ---- Singleton ----
_worker = None


def start(app_name="Maya"):
    """Start the Maya task worker (idempotent). Call this from userSetup.py or a Prism hook."""
    global _worker
    if _worker is not None:
        print("[worker] Already running.")
        return _worker
    _worker = MayaWorker(app_name)
    _worker.start()
    return _worker


def stop():
    global _worker
    if _worker:
        _worker.stop()
        _worker = None


# ---- Run directly (Script Editor) ----
if __name__ == "__main__" or __name__ == "__builtin__":
    print("=" * 50)
    print("Maya Task Worker")
    print("  Server: {}".format(_url()))
    print("  PID:    {}".format(os.getpid()))
    print("  Registered handlers: {}".format(list(HANDLERS.keys())))
    print("=" * 50)
    start()