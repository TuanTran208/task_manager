# Plugin Administration & HMR

## Sub-features

- Inspecting live Tier-3 provider/feature Fiber states (`GET /plugins`).
- Dynamically toggling optional plugins at runtime with persistence (`POST /plugins/{entry_id}/toggle`).
- Triggering transactional 3-phase hot reload and syntax-error rollback (`POST /plugins/reload`).

## How to get to it (user POV)

Operators inspect active plugins at `/plugins`, disable/re-enable optional features (like `feature.legacy_ui`, `feature.mcp_server`, or `provider.spawner`) without restarting the server, or trigger HMR reloads after editing files under `unified_server/plugins/`.

## Driving it with HTTP

1. Verify initial state: `GET /plugins` — all non-disabled entries must have `"state": "active"`.
2. Toggle an optional feature (e.g., `feature.legacy_ui`):
   - `POST /plugins/feature.legacy_ui/toggle` with `{"disabled": true}`.
   - Confirm `GET /ui` returns `404` and `entries.yml` in `<LOCALAPPDATA>\Prism\unified_task_service\` persists the override.
   - Re-enable with `{"disabled": false}` and confirm `GET /ui` returns `200`.
3. For HMR reload/rollback verification, run:
   ```powershell
   .\unified_server\.venv\Scripts\python.exe -m pytest unified_server\tests\test_loader.py unified_server\tests\test_server_plugins.py -v
   ```

## Gotchas

- `UNIFIED_HMR` defaults to `1` in `server.py:main()`. In isolated verification runs where you aren't testing HMR, set `UNIFIED_HMR=0` to avoid unnecessary filesystem polling.
- Toggling a provider plugin (e.g., `provider.spawner`) drains dependents via `Fiber` inertial unloading — check `/plugins` afterward to verify dependents settled back into `active` (for optional injects) or `inactive` (for required injects).
