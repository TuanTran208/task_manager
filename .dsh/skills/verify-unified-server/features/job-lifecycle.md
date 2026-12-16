# Job Lifecycle & Reaper Archiving

## Sub-features

- Submitting single or batch jobs (`POST /jobs`, `submit_job.py`).
- Worker registration and PID liveness tracking (`POST /workers/register`, `GET /workers`).
- Atomic task claim, lease heartbeat, and completion (`POST /tasks/claim`, `/tasks/{id}/heartbeat`, `/tasks/{id}/complete`).
- Job controls: retry failed (`POST /jobs/{id}/retry_failed`), cancel (`POST /jobs/{id}/cancel`), delete (`DELETE /jobs/{id}`).
- Reaper 5-second background loop finalizing completed jobs, writing reports, and moving YAML files to `jobs/archive/`.

## How to get to it (user POV)

Artists submit playblast/export jobs from Prism or `submit_job.py`, monitor progress in `/app` or via `submit_job.py --watch <job_id>`, while `maya_worker.py` (or `test_worker.py`) polls, heartbeats, and reports task completion.

## Driving it with HTTP / CLI

1. Launch an isolated server with `UNIFIED_NO_SPAWN=1` and a temp `LOCALAPPDATA` (or run `smoke_verify.py e2e`).
2. Submit a job:
   ```powershell
   $env:PRISM_TASK_SERVICE_URL = "http://127.0.0.1:<PORT>"
   .\unified_server\.venv\Scripts\python.exe unified_server\submit_job.py
   ```
3. Register a worker, claim the task, send a heartbeat, and complete it (`POST /workers/register` → `POST /tasks/claim` → `POST /tasks/{id}/heartbeat` → `POST /tasks/{id}/complete`).
4. Poll `GET /jobs/{job_id}` until `status == "done"` and verify `<LOCALAPPDATA>\Prism\unified_task_service\jobs\archive\<job_id>.yml` and `workers.yml` exist on disk.

## Gotchas

- Always set `UNIFIED_NO_SPAWN=1` during automated verification so the Reaper spawn gate does not invoke `VsRunner.bat` and open Maya.
- Reaper runs every `reaper_sec` (default 5s); allow up to ~10–12s after task completion for archiving and report generation.
- `workers.yml` keys PIDs as integers/strings across YAML roundtrips — verify with `tests/test_store.py::test_yaml_pid_key_roundtrip` after any `store.py` change.
