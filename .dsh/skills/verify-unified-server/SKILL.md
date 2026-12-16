---
name: verify-unified-server
description: Launch an isolated unified_server instance, run a read-only doctor check, drive real REST/CLI/WebSocket/QC/dashboard flows end to end, capture surviving evidence, and tear down cleanly. Use whenever proving runtime behavior for Studio Task Manager (unified_server) after code changes or bug fixes.
---

# Verify Unified Server

Scripted end-to-end verification for `unified_server/` (REST API, YAML persistence, Reaper loop, worker protocol, WebSocket `/ws`, `/plugins` Fiber runtime, QC staging/promotion, and `/app` web dashboard).

## Isolation Rules

Two instances **can** run side by side safely if you override **both** the port and `LOCALAPPDATA`:
- `UNIFIED_TASK_SERVICE_PORT=<free_port>` avoids colliding with a live production server on `4100`.
- `LOCALAPPDATA=<temp_dir>` isolates `jobs/`, `archive/`, `workers.yml`, `reports/`, `entries.yml`, `config.json`, and `service.log` under `<temp_dir>\Prism\unified_task_service\`.
- `UNIFIED_NO_SPAWN=1` prevents Reaper from launching real Maya via `VsRunner.bat`.
- **QC directory gotcha:** Running `server.py` directly points `qc_dir` at the real repository folder `unified_server/plugins/qc/`. Never run `/qc/plugins/propose` against `server.py` without either deleting the test plugin (`DELETE /qc/plugins/<name>`) afterward or launching via `create_app(..., qc_dir=temp_qc_dir)`.

## Launch

Start an isolated verification server from `unified_server/` (replace `<PORT>` and `<SCRATCH>` with a free port and temp directory):

```powershell
$scratch = Join-Path $env:TEMP ("unified-verify-" + [guid]::NewGuid().ToString("N").Substring(0,8))
New-Item -ItemType Directory -Force -Path $scratch | Out-Null
$env:LOCALAPPDATA = $scratch
$env:UNIFIED_TASK_SERVICE_PORT = "4199"
$env:UNIFIED_NO_SPAWN = "1"
$env:UNIFIED_HMR = "0"
$proc = Start-Process -FilePath ".\.venv\Scripts\python.exe" -ArgumentList "server.py" -WorkingDirectory "E:\MyProject\task_manager\unified_server" -PassThru
```

**Ready check (not just socket open):** Wait until BOTH:
1. `GET http://127.0.0.1:<PORT>/health` returns HTTP 200 with `"status": "ok"`.
2. `GET http://127.0.0.1:<PORT>/plugins` returns HTTP 200 and every non-disabled entry reports `"state": "active"` (confirming `reconciler.reconcile()` finished mounting providers and feature routers).

## Doctor

Run this read-only check first against any target server (isolated or live) before driving features:

```powershell
.\unified_server\.venv\Scripts\python.exe .dsh\skills\verify-unified-server\scripts\smoke_verify.py doctor --url http://127.0.0.1:4100
```

It checks `/health`, `/plugins` Fiber states, `/task_types`, `/workers`, `/clients`, `/qc/plugins`, and `/app/` HTML delivery without mutating state.

## Drive

See the maintained feature map in `features/README.md` before choosing what to prove:

- `features/job-lifecycle.md` — submit job, register worker, claim/heartbeat/complete, YAML persistence & Reaper archiving.
- `features/plugin-admin-and-hmr.md` — `/plugins` Fiber inspection, runtime toggle, and HMR reload/rollback.
- `features/qc-staging-and-promotion.md` — AST guard, `qc_staging` isolation, dry-run hash, `StaleDryRunError`, and promotion.
- `features/web-dashboard-and-ws.md` — `/app`, `/app/qc-studio.html`, `/dashboard`, `/ui`, and `/ws` registration/ping/push.

Or run the bundled isolated end-to-end smoke harness (launches its own isolated server on an ephemeral free port, runs Doctor, exercises Job Lifecycle + WebSocket + Dashboard + Plugin Snapshot, saves evidence, and tears down cleanly):

```powershell
.\unified_server\.venv\Scripts\python.exe .dsh\skills\verify-unified-server\scripts\smoke_verify.py e2e --evidence-dir "$env:TEMP\unified-verify-evidence"
```

## Evidence

- Store proof artifacts in an explicit `--evidence-dir` outside the scratch `LOCALAPPDATA` folder (for example, `%TEMP%\unified-verify-evidence\<run-id>\`) so teardown never deletes the proof.
- Proof standards:
  1. Exercise the real HTTP/CLI/WebSocket user path, never internal Python setters.
  2. Capture both the action and the resulting observable state (HTTP status + response JSON, WS frames, YAML job/archive files on disk, `service.log`).
  3. Verify side effects (job archived on disk, worker registered in `workers.yml`) alongside API responses.
  4. For `pytest` regression runs alongside live checks:
     ```powershell
     .\unified_server\.venv\Scripts\python.exe -m pytest unified_server\tests -v -k "not test_spawner_dry_run"
     ```
     (`test_spawner_dry_run` checks live `VSPROJECT` in the shell environment.)

## Cleanup

- **Never** kill by process name (`Stop-Process -Name python` would kill unrelated servers or DSH tools). Stop only the exact PID you started:
  ```powershell
  Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
  Remove-Item -Recurse -Force $scratch -ErrorAction SilentlyContinue
  ```
- Confirm after cleanup that the evidence directory still exists and contains the saved report and `service.log` copy.

## Helpers

- `scripts/smoke_verify.py` — self-contained verification CLI using `unified_server\.venv\Scripts\python.exe`:
  - `doctor --url <url>` — read-only health/plugin/route probe.
  - `e2e --evidence-dir <dir>` — isolated full lifecycle launch → doctor → drive → capture evidence → teardown → verify evidence survived.
