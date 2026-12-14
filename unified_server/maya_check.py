"""Maya connection checker — run this in Maya's Script Editor to diagnose task client.

Shows exactly what task_client.py does: registers with the server, polls for tasks,
and displays status. Run this when Maya is launched by the Reaper to verify the
full pipeline is connected.

Usage in Maya Script Editor (Python tab):
    exec(open(r"E:\MyProject\task_manager\unified_server\maya_check.py").read())
"""
from __future__ import print_function

import json
import os
import sys
import time
import traceback

# ---- Python 2/3 compatible urllib ----
try:
    import urllib.request as _urllib
    import urllib.error as _urllib_error
except ImportError:
    import urllib2 as _urllib  # Maya 2020-2022


def _url(path=""):
    base = os.environ.get("PRISM_TASK_SERVICE_URL", "http://127.0.0.1:4100").rstrip("/")
    return base + path


def _post(path, body=None):
    data = json.dumps(body or {}).encode("utf-8")
    req = _urllib.Request(_url(path), data=data,
                          headers={"Content-Type": "application/json"})
    req.get_method = lambda: "POST"
    try:
        resp = _urllib.urlopen(req, timeout=10)
        if resp.getcode() == 204:
            return None
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else None
    except _urllib_error.HTTPError as e:
        if e.code == 204:
            return None
        raise


def _get(path):
    resp = _urllib.urlopen(_url(path), timeout=5)
    return json.loads(resp.read().decode("utf-8"))


def main():
    pid = os.getpid()
    url = _url()
    print("=" * 60)
    print("Maya Task Client Check")
    print("=" * 60)
    print("  PID:      {}".format(pid))
    print("  URL:      {}".format(url))
    print("  PRISM_ROOT:       {}".format(os.environ.get("PRISM_ROOT", "(not set)")))
    print("  PRISM_TASK_SERVICE_URL: {}".format(os.environ.get("PRISM_TASK_SERVICE_URL", "(not set)")))
    print("  UNIFIED_TASK_JOB_ID:   {}".format(os.environ.get("UNIFIED_TASK_JOB_ID", "(not set)")))
    print("  VSPROJECT: {}".format(os.environ.get("VSPROJECT", "(not set)")))
    print()

    # Step 1: Health check
    print("[1/4] Checking server health...")
    try:
        health = _get("/health")
        print("  Server: {}  workers online: {}  mcp: {}".format(
            health.get("status"), health.get("workers_online", 0), health.get("mcp_enabled", False)))
    except Exception as e:
        print("  FAILED: {}".format(e))
        print("  Is the server running? Start it with: uv run server.py")
        return

    # Step 2: Register this Maya instance
    print("[2/4] Registering as worker...")
    try:
        _post("/workers/register", {
            "pid": pid,
            "app_name": "Maya",
            "metadata": {"maya_version": os.environ.get("VSMAYA", ""),
                         "project": os.environ.get("VSPROJECT", "")}
        })
        print("  Registered successfully. Check http://127.0.0.1:4100/dashboard")
    except Exception as e:
        print("  FAILED: {}".format(e))
        traceback.print_exc()
        return

    # Step 3: Check for pending tasks
    print("[3/4] Checking for pending jobs...")
    try:
        jobs = _get("/jobs?limit=5")
        pending = [j for j in jobs if j.get("status") in ("pending", "running")]
        if pending:
            print("  {} pending job(s):".format(len(pending)))
            for j in pending:
                tasks = j.get("tasks") or []
                done = sum(1 for t in tasks if t.get("status") == "done")
                print("    {}  [{}/{} done]  {}".format(j["id"], done, len(tasks), j.get("title", "")))
        else:
            print("  No pending jobs.")
    except Exception as e:
        print("  Could not fetch jobs: {}".format(e))

    # Step 4: Poll for a task (one attempt)
    print("[4/4] Polling for a task (one attempt)...")
    try:
        task = _post("/tasks/claim", {"pid": pid, "app_name": "Maya"})
        if task is None:
            print("  No task available right now.")
            print("  (task_client.py will keep polling every 5 seconds)")
        else:
            payload = task.get("payload") or {}
            print("  GOT TASK: {} ({})".format(task["id"], task.get("type", "?")))
            print("    Scene: {}".format(payload.get("scenefile", "")))
            print("    Shot:  {}-{}".format(payload.get("seq", ""), payload.get("shot", "")))
            print("  (You can now run the playblast handler on this task)")
    except _urllib_error.HTTPError as e:
        if e.code == 204:
            print("  No task available (204). Normal — task_client.py will retry.")
        else:
            print("  Error: HTTP {}".format(e.code))
    except Exception as e:
        print("  Error: {}".format(e))

    print()
    print("=" * 60)
    print("All checks complete.")
    print("=" * 60)


if __name__ == "__main__" or __name__ == "__builtin__":
    main()