r"""Maya task worker -- standalone, drop-in for unified_server.

Copy this file to any location Maya's Python can reach, then start it from
userSetup.py or a Prism hook.

HOW TO USE IN MAYA
==================
Option A - Script Editor:
    exec(open(r'E:/MyProject/task_manager/unified_server/maya_worker.py').read())

Option B - Auto-start:
    Copy to your Prism Scripts folder
    Add to userSetup.py:  import maya_worker; maya_worker.start()
"""
from __future__ import print_function

import json
import os
import sys
import threading
import time
import traceback

try:
    import urllib.request as _request
    import urllib.error as _error
except ImportError:
    import urllib2 as _request
    import urllib2 as _error

_maya = None


def _get_maya():
    global _maya
    if _maya is None:
        import maya.cmds as cmds
        import maya.utils as utils
        _maya = (cmds, utils)
    return _maya


DEFAULT_URL = "http://127.0.0.1:4100"
HEARTBEAT_SEC = 60
POLL_SEC = 5
HANDLERS = {}


def handler(task_type):
    def deco(fn):
        HANDLERS[task_type] = fn
        return fn
    return deco


# ---- Try to load the real playblast handler from handlers/ ----
_HANDLERS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "handlers")
if os.path.isdir(_HANDLERS_DIR) and _HANDLERS_DIR not in sys.path:
    sys.path.insert(0, os.path.dirname(_HANDLERS_DIR))  # parent so "import handlers.playblast" works

try:
    import handlers.playblast as _pb
    HANDLERS["playblast"] = _pb.run
    print("[worker] Loaded real playblast handler from handlers/playblast.py")
except ImportError:
    print("[worker] handlers/playblast.py not found — using placeholder")

try:
    import handlers.qc_validate as _qc
    HANDLERS["qc_validate"] = _qc.run
    print("[worker] Loaded qc_validate handler from handlers/qc_validate.py")
except ImportError:
    print("[worker] handlers/qc_validate.py not found")

try:
    import handlers.usd_export as _usd
    HANDLERS["usd_export"] = _usd.run
    print("[worker] Loaded usd_export handler from handlers/usd_export.py")
except ImportError:
    print("[worker] handlers/usd_export.py not found")


# ---- Fallback handlers for non-playblast task types ----
@handler("fbx_export")
def _handle_fbx_export(payload, ctx):
    print("  [fbx_export] {} -> {}".format(
        payload.get("scenefile", ""), payload.get("output_path", "")))
    return {"output": payload.get("output_path", ""), "status": "skipped"}


@handler("python_script")
def _handle_python_script(payload, ctx):
    script = payload.get("script_path", "")
    args = json.loads(payload.get("args_json", "{}"))
    print("  [python_script] {}".format(script))
    import subprocess
    subprocess.Popen([sys.executable, script], env=dict(os.environ, **args))
    return {"output": "", "status": "skipped"}


# ---- Fallback playblast (if handlers/playblast.py unavailable) ----
if "playblast" not in HANDLERS:
    @handler("playblast")
    def _handle_playblast(payload, ctx):
        print("  [playblast] placeholder — configure handlers/playblast.py for real playblast")
        return {"output": "", "status": "skipped"}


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


# ---- Prism core auto-detection ----
def _detect_prism_core():
    """Try to find the Prism core object (pcore) in Maya's environment."""
    # Method 1: Maya's global namespace (Prism stores it in various places)
    import __main__ as _main
    for name in ("pcore", "core", "prism_core", "PrismCore"):
        obj = getattr(_main, name, None)
        if obj is not None and hasattr(obj, "getStateManager"):
            return obj

    # Method 2: Check common Prism module paths
    for mod in ("PrismCore", "prism.prism_core", "core"):
        try:
            m = __import__(mod)
            return m
        except ImportError:
            pass

    # Method 3: sys.modules
    for name, mod in list(sys.modules.items()):
        if "prism" in name.lower() or "core" in name.lower():
            if hasattr(mod, "getStateManager") or hasattr(mod, "prismRoot"):
                return mod

    return None


class MayaWorker:
    def __init__(self, app_name="Maya", ctx=None):
        self.app_name = app_name
        self.pid = os.getpid()
        self.ctx = ctx or _detect_prism_core()  # Prism core object, passed to handlers
        if self.ctx:
            print("[worker] Prism core detected: {}".format(type(self.ctx).__name__))
        else:
            print("[worker] WARNING: No Prism core (ctx) available - playblast will fail")
        self._stop = threading.Event()
        self._thread = None

    def register(self):
        return _post("/workers/register", {
            "pid": self.pid, "app_name": self.app_name,
            "metadata": {
                "maya": os.environ.get("VSMAYA", ""),
                "project": os.environ.get("VSPROJECT", ""),
                "handlers": sorted(HANDLERS.keys()),
                "spawned_by_server": is_spawned_by_server(),
                "launched_by_job": os.environ.get("UNIFIED_TASK_JOB_ID") or None,
            }})

    def claim(self):
        return _post("/tasks/claim", {"pid": self.pid, "app_name": self.app_name})

    def heartbeat(self, task_id):
        return _post("/tasks/{}/heartbeat".format(task_id), {"pid": self.pid})

    def complete(self, task_id, ok, result, error):
        return _post("/tasks/{}/complete".format(task_id),
                     {"ok": ok, "result": result, "error": error})

    def _run(self):
        registered = False
        while not self._stop.is_set():
            try:
                if not registered:
                    self.register()
                    registered = True
                    print("[worker] Registered PID={} -> {}".format(self.pid, _url()))

                task = self.claim()
                if task is None:
                    time.sleep(POLL_SEC)
                    continue

                task_id = task["id"]
                ttype = task.get("type", "?")
                p = task.get("payload") or {}
                print("\n[worker] CLAIMED {} ({}) {}-{} {}".format(
                    task_id, ttype, p.get("seq", ""), p.get("shot", ""),
                    p.get("scenefile", "")))

                ok, result, error = self._run_on_main(task)

                self.complete(task_id, ok, result, error)
                if ok:
                    print("[worker] DONE {} -> {}".format(task_id, result.get("output", "")))
                else:
                    print("[worker] FAIL {}: {}".format(task_id, error))

                if task.get("quit_after"):
                    print("[worker] quit_after set -> shutting down")
                    self.stop()
                    cmds, _ = _get_maya()
                    cmds.quit(force=True)
                    return

            except (_error.URLError, OSError) as e:
                print("[worker] Offline ({}) retry in {}s...".format(e, POLL_SEC))
                registered = False
                time.sleep(POLL_SEC)
            except Exception as e:
                print("[worker] Error: {}".format(e))
                traceback.print_exc()
                time.sleep(POLL_SEC)

    def _run_on_main(self, task):
        task_id = task["id"]
        ttype = task.get("type", "?")
        payload = task.get("payload") or {}

        hb_stop = threading.Event()

        def _hb():
            while not hb_stop.is_set():
                try:
                    self.heartbeat(task_id)
                except Exception:
                    pass
                hb_stop.wait(HEARTBEAT_SEC)

        hb_thread = threading.Thread(target=_hb, daemon=True)
        hb_thread.start()

        try:
            cmds, utils = _get_maya()
            fn = HANDLERS.get(ttype)
            if fn is None:
                raise LookupError("No handler for '{}'".format(ttype))
            print(fn)
            result = utils.executeInMainThreadWithResult(fn, payload, self.ctx)
            return True, result if result else {}, None
        except Exception:
            return False, None, traceback.format_exc()
        finally:
            hb_stop.set()
            hb_thread.join(timeout=5)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="MayaWorker", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()


_worker = None


def is_spawned_by_server():
    """True when this DCC process was launched by the task server's spawner."""
    return (
        os.environ.get("UNIFIED_SPAWNED_BY_SERVER") == "1"
        or bool(os.environ.get("UNIFIED_TASK_JOB_ID"))
    )


def start(app_name="Maya", ctx=None, only_if_spawned=False):
    """Start the Maya task worker (idempotent).

    Pass ``only_if_spawned=True`` (or call ``start_if_spawned()``) from startup
    scripts like ``userSetup.py`` so interactive artist Maya sessions do NOT
    register as background workers.
    """
    global _worker
    if only_if_spawned and not is_spawned_by_server():
        print("[worker] Skipping auto-start: process was not spawned by task server (UNIFIED_SPAWNED_BY_SERVER != 1)")
        return None
    if _worker is not None:
        print("[worker] Already running")
        return _worker
    _worker = MayaWorker(app_name, ctx=ctx)
    _worker.start()
    return _worker


def start_if_spawned(app_name="Maya", ctx=None):
    """Safe startup hook for userSetup.py / Prism init: only registers if spawned by server."""
    return start(app_name=app_name, ctx=ctx, only_if_spawned=True)


def stop():
    global _worker
    if _worker:
        _worker.stop()
        _worker = None


if __name__ == "__main__" or __name__ == "__builtin__":
    print("=" * 50)
    print("Unified Server Maya Worker")
    print("  URL:      {}".format(_url()))
    print("  PID:      {}".format(os.getpid()))
    print("  Handlers: {}".format(list(HANDLERS.keys())))
    print("=" * 50)
    start()