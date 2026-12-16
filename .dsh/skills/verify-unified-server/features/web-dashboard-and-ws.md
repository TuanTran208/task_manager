# Web Dashboard & WebSocket Push

## Sub-features

- Main dark-theme web dashboard (`/app/`, `/app/app.js`, `/app/styles.css`).
- Dedicated AI QC Studio window (`/app/qc-studio.html`, `/app/qc-studio.js`).
- Legacy inline dashboard (`/dashboard`) and Jinja2 board (`/ui`).
- Real-time WebSocket push channel (`WS /ws`) with registration handshake, `ping`/`pong`, `task_result` reporting, and `GET /clients` registry visibility.

## How to get to it (user POV)

Users open `http://127.0.0.1:4100/app` in a browser to monitor workers, submit jobs from `/task_types`, inspect job details/QC logs, and open `/app/qc-studio.html` for QC authoring. Connected WebSocket clients register on `ws://127.0.0.1:4100/ws`.

## Driving it with HTTP / WebSocket

1. Verify static and server-rendered pages return HTTP 200 with expected markup:
   - `GET /app/`
   - `GET /app/qc-studio.html`
   - `GET /dashboard`
   - `GET /ui`
2. Connect to `ws://127.0.0.1:<PORT>/ws`:
   - Confirm immediate receipt of `{"type": "registration", "client_id": "..."}`.
   - Send `{"type": "ping"}` and confirm `{"type": "pong"}`.
   - While connected, confirm `GET /clients` includes the connected `client_id`.
3. `smoke_verify.py e2e` drives `/app/`, `/app/qc-studio.html`, and the `/ws` registration + ping/pong handshake automatically.

## Gotchas

- `frontend/app.js` derives its API base URL from `window.location.origin` except on dev ports `5500`/`3000` (where it falls back to `http://127.0.0.1:4100`). Serving `/app` directly from the isolated server port ensures API calls hit that exact instance.
- Check `frontend/app.js` and `frontend/qc-studio.js` whenever changing response field names in `job_routes.py` or `qc_routes.py` — vanilla JS has no compile-time type check.
