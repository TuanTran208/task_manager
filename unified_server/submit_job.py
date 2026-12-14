"""Test job submitter — mimics what the Prism plugin does when an artist submits.

Usage:
  python submit_job.py                          # single shot
  python submit_job.py --batch 3                # 3 fake shots
  python submit_job.py --list                   # show recent jobs
  python submit_job.py --status <job_id>        # check a specific job
  python submit_job.py --retry <job_id>         # retry failed tasks
  python submit_job.py --cancel <job_id>        # cancel a job
  python submit_job.py --watch <job_id>         # watch live
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

HTTP_TIMEOUT = 30


def _url(path=""):
    base = os.environ.get("PRISM_TASK_SERVICE_URL", "http://127.0.0.1:4100").rstrip("/")
    return base + path


def get(path):
    with urllib.request.urlopen(_url(path), timeout=HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post(path, body=None):
    data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(_url(path), data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        if resp.status == 204:
            return None
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else None


def delete(path):
    req = urllib.request.Request(_url(path), method="DELETE")
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else {}


# ---------------------------------------------------------------------------
# Shot generator
# ---------------------------------------------------------------------------
def _fake_shots(count=1):
    shots = []
    for i in range(count):
        seq = f"sq{10 + i // 10:03d}"
        shot = f"sh{20 + i:03d}"
        path = f"D:/projects/demo/shots/{seq}/{shot}/publish/maya/{seq}_{shot}_anim_v001.ma"
        shots.append((seq, shot, path))
    return shots


# ---------------------------------------------------------------------------
# Build job body
# ---------------------------------------------------------------------------
def build_job(scene_files, task_type="playblast", app_name="Maya"):
    tasks = []
    for seq, shot, scenefile in scene_files:
        tasks.append({
            "type": task_type,
            "app_name": app_name,
            "max_attempts": 2,
            "payload": {
                "seq": seq,
                "shot": shot,
                "scenefile": scenefile.replace("\\", "/"),
                "config": {},
            },
        })
    n = len(tasks)
    return {
        "kind": task_type,
        "title": f"{n} shot" if n == 1 else f"{n} shots",
        "project": os.environ.get("VSPROJECT", "demo"),
        "user": os.environ.get("USERNAME", "test"),
        "config": {},
        "tasks": tasks,
    }


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------
ICON = {"done": "  OK", "running": " ...", "pending": "  . ", "failed": "  !!", "cancelled": "  XX"}


def _print_job(job, full=False):
    tasks = job.get("tasks") or []
    done = sum(1 for t in tasks if t.get("status") == "done")
    fail = sum(1 for t in tasks if t.get("status") == "failed")
    icon = ICON.get(job["status"], "   ")
    print(f"{icon} {job['id']}  [{job['status']:>9}]  {done}/{len(tasks)} done"
          f"{'  FAIL' if fail else ''}  {job.get('title','')}")
    if full:
        for t in tasks:
            p = t.get("payload") or {}
            r = t.get("result") or {}
            out = r.get("output") or t.get("error") or "-"
            si = ICON.get(t.get("status"), "   ")
            print(f"     {si} [{t.get('status',''):>9}]  "
                  f"{p.get('seq','')}-{p.get('shot','')}  -> {out}")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def cmd_submit(args):
    count = args.batch or 1
    task_type = args.type or "playblast"
    app_name = args.app or "Maya"
    shots = _fake_shots(count)
    body = build_job(shots, task_type=task_type, app_name=app_name)

    print(f"Submitting {count} {task_type} task(s) for {app_name}...")
    try:
        result = post("/jobs", body)
        job_id = result["job_id"]
        print(f"  Submitted: {job_id}")
        print(f"  Dashboard: {_url('/dashboard')}")
    except urllib.error.HTTPError as e:
        body_err = ""
        try:
            body_err = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        print(f"  ERROR HTTP {e.code}: {body_err}")
        sys.exit(1)

    # Give worker a moment, then show status
    time.sleep(3)
    try:
        job = get(f"/jobs/{job_id}")
        print()
        _print_job(job, full=True)
    except Exception:
        pass


def cmd_list(args):
    limit = args.limit or 10
    try:
        jobs = get(f"/jobs?limit={limit}")
    except Exception as e:
        print(f"Server unreachable at {_url()}: {e}")
        sys.exit(1)
    if not jobs:
        print("No jobs yet.")
        return
    print(f"Recent {len(jobs)} job(s):\n")
    for job in jobs:
        _print_job(job)


def cmd_status(args):
    job_id = args.status
    try:
        _print_job(get(f"/jobs/{job_id}"), full=True)
    except urllib.error.HTTPError:
        print(f"Job not found: {job_id}")
        sys.exit(1)


def cmd_retry(args):
    job_id = args.retry
    try:
        r = post(f"/jobs/{job_id}/retry_failed", {})
        print(f"Reset {r.get('reset', 0)} failed task(s) in {job_id}")
    except urllib.error.HTTPError as e:
        print(f"Error: HTTP {e.code}")
        sys.exit(1)


def cmd_cancel(args):
    try:
        post(f"/jobs/{args.cancel}/cancel", {})
        print(f"Cancelled {args.cancel}")
    except urllib.error.HTTPError as e:
        print(f"Error: HTTP {e.code}")
        sys.exit(1)


def cmd_delete(args):
    try:
        delete(f"/jobs/{args.delete}")
        print(f"Deleted {args.delete}")
    except urllib.error.HTTPError as e:
        print(f"Error: HTTP {e.code}")
        sys.exit(1)


def cmd_watch(args):
    job_id = args.watch
    try:
        while True:
            job = get(f"/jobs/{job_id}")
            tasks = job.get("tasks") or []
            done = sum(1 for t in tasks if t.get("status") == "done")
            fail = sum(1 for t in tasks if t.get("status") == "failed")
            run = sum(1 for t in tasks if t.get("status") == "running")
            print(f"\r[{job['status']}] {done}/{len(tasks)} done  running={run}  failed={fail}  ", end="")
            if job["status"] in ("done", "failed", "cancelled"):
                print()
                _print_job(job, full=True)
                break
            time.sleep(2)
    except KeyboardInterrupt:
        print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="Submit test jobs to the task server")
    p.add_argument("--batch", type=int, metavar="N", help="Submit N fake shots")
    p.add_argument("--type", type=str, help="Task type: playblast, fbx_export, qc_validate, python_script")
    p.add_argument("--app", type=str, help="Target: Maya, Unreal, Python")
    p.add_argument("--list", action="store_true", help="List recent jobs")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--status", type=str, metavar="JOB_ID")
    p.add_argument("--retry", type=str, metavar="JOB_ID")
    p.add_argument("--cancel", type=str, metavar="JOB_ID")
    p.add_argument("--delete", type=str, metavar="JOB_ID")
    p.add_argument("--watch", type=str, metavar="JOB_ID")
    args = p.parse_args()

    if args.list:         cmd_list(args)

    elif args.status:     cmd_status(args)
    elif args.retry:      cmd_retry(args)
    elif args.cancel:     cmd_cancel(args)
    elif args.delete:     cmd_delete(args)
    elif args.watch:      cmd_watch(args)
    else:                 cmd_submit(args)


if __name__ == "__main__":
    main()