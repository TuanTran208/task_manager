# Unified Server — Feature Verification Map

Index of user-facing features in `unified_server/` and how to prove each one works against a running instance.

| Feature | File | Primary Surface |
|---|---|---|
| Job Lifecycle & Reaper Archiving | `job-lifecycle.md` | REST (`/jobs`, `/workers/register`, `/tasks/*`), `submit_job.py`, `test_worker.py`, YAML store |
| Plugin Administration & HMR | `plugin-admin-and-hmr.md` | REST (`/plugins`, `/plugins/{id}/toggle`, `/plugins/reload`), Fiber runtime |
| AI QC Staging & Promotion | `qc-staging-and-promotion.md` | REST (`/qc/plugins*`, `/qc/run`), AST guard, `qc_staging` realm |
| Web Dashboard & WebSocket Push | `web-dashboard-and-ws.md` | `/app`, `/app/qc-studio.html`, `/dashboard`, `/ui`, `WS /ws` |

When modifying any feature above, run both `pytest` and the live drive steps in its feature file.
