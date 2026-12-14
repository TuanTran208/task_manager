"""Fake polling worker v2 — simulates task_client.py inside Maya.

Features:
- Auto-registers on startup and after server disconnection
- Polls for tasks, heartbeats while working, reports results
- Survives server restart: detects disconnection, re-registers when server returns

Usage:
  python test_worker.py
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

URL = os.environ.get("PRISM_TASK_SERVICE_URL", "http://127.0.0.1:4100").rstrip("/")
PID = os.getpid()
APP_NAME = "Maya"
HTTP_TIMEOUT = 30
POLL_SEC = 3


def api_post(path, body=None):
    data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(
        URL + path, data=data,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        if resp.status == 204:
            return None
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else None


def main():
    print(f"Worker PID={PID}  ->  {URL}")
    print("(Ctrl+C to stop | kill server to test reconnection)\n")

    registered = False

    while True:
        try:
            # Re-register if connection was lost (e.g. server restart)
            if not registered:
                api_post("/workers/register", {"pid": PID, "app_name": APP_NAME, "metadata": {"test": True}})
                registered = True
                print("[register] Worker registered")

            # Poll for pending task
            task = api_post("/tasks/claim", {"pid": PID, "app_name": APP_NAME})

            if task is None:
                sys.stdout.write(".")
                sys.stdout.flush()
                time.sleep(POLL_SEC)
                continue

            task_id = task["id"]
            ttype = task.get("type", "?")
            p = task.get("payload", {})
            seq, shot = p.get("seq", ""), p.get("shot", "")
            scene = p.get("scenefile", "")

            print(f"\n[claim]  {task_id}  ({ttype})  {seq}-{shot}  {scene}")

            # Heartbeat while "working"
            for _ in range(3):
                time.sleep(1)
                try:
                    api_post(f"/tasks/{task_id}/heartbeat", {"pid": PID})
                except Exception:
                    pass

            # Report success
            api_post(f"/tasks/{task_id}/complete", {
                "ok": True,
                "result": {"output": f"D:/output/{seq}_{shot}_playblast.mp4", "qc": True},
            })
            print(f"[done]   {task_id}  ->  D:/output/{seq}_{shot}_playblast.mp4")

        except (urllib.error.URLError, ConnectionRefusedError, OSError, TimeoutError) as e:
            print(f"\n[offline] Server unreachable ({type(e).__name__}) -> reconnecting...")
            registered = False
            time.sleep(POLL_SEC)

        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            if e.code in (404, 503):
                print(f"\n[warn]   Server returned {e.code} -> re-registering...")
                registered = False
            else:
                print(f"\n[error]  HTTP {e.code}: {body}")
            time.sleep(POLL_SEC)

        except KeyboardInterrupt:
            print("\n[stop]   Worker stopped")
            break


if __name__ == "__main__":
    main()