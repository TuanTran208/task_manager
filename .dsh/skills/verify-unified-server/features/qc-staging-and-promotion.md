# AI QC Staging & Promotion

## Sub-features

- Listing and inspecting QC plugins (`GET /qc/plugins`, `GET /qc/plugins/{name}`).
- Proposing candidate rules with static AST guard (`POST /qc/plugins/propose`).
- Dry-running in isolated `qc_staging` realm (`POST /qc/plugins/{name}/dry_run`).
- Promoting to production with SHA-256 dry-run hash enforcement (`POST /qc/plugins/{name}/approve` — rejects stale edits with HTTP `409 StaleDryRunError`).
- Disabling, deleting, running server/DCC QC checks (`POST /qc/run`, `POST /qc/plugins/{name}/test_scene`), and AI Studio endpoints (`/qc/ai/status`, `/qc/ai/models`, `/qc/ai/chat`).

## How to get to it (user POV)

Pipeline TDs open `/app/qc-studio.html`, author or AI-generate a QC rule, dry-run it against sample input or a test scene, and approve it so production jobs (`playblast`, `qc_validate`) execute the rule automatically.

## Driving it with HTTP / Pytest

1. **Safe isolated run:** Run the full QC workflow suite (which isolates `qc_dir` into pytest `tmp_path` so the repo's `unified_server/plugins/qc/` stays untouched):
   ```powershell
   .\unified_server\.venv\Scripts\python.exe -m pytest unified_server\tests\test_qc_workflow.py -v
   ```
2. **Live server check (read-only by default):**
   - `GET /qc/plugins` — verify built-in plugins (`playblast_output_qc`, etc.) are listed with stage metadata.
   - `POST /qc/plugins/propose` with an unsafe import (e.g., `import subprocess`) — confirm HTTP `400` and no file written to `plugins/qc/`.
   - If testing full propose → dry_run → approve against a live server, use a unique name (e.g., `verify_tmp_rule`) and **always** call `DELETE /qc/plugins/verify_tmp_rule` in cleanup and verify `git status` shows no stray file in `unified_server/plugins/qc/`.

## Gotchas

- `server.py:main()` defaults `qc_dir` to the repo's real `unified_server/plugins/qc/` folder regardless of `LOCALAPPDATA`. Never leave proposed test plugins behind there.
- `/qc/ai/chat` calls `http://127.0.0.1:38471/litellm/v1` by default (falling back to offline templates or returning SSO auth errors if unreachable). Check `/qc/ai/status` before assuming live LLM connectivity.
