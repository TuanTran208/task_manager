# Unified Task Server

Combines the best of both `server_v2` (WebSocket push + ConnectedClient registry) and `TaskService` (YAML persistence + crash recovery + auto-spawn).

## Quick Start

```bash
uv sync
uv run server
$env:VSRUNNER = "C:\vsTools2\VsRunner.bat"
$env:VSPROJECT = "ARK"
$env:VSMAYA = "maya2026"
uv run server.py
```

Server at `http://127.0.0.1:4100`  
Dashboard at `http://127.0.0.1:4100/dashboard`

## Features

- **ConnectedClient registry** — live tracking of all DCC/engine instances (idle/busy/offline)
- **WebSocket push dispatch** — tasks pushed to idle clients instantly, zero polling
- **HTTP polling fallback** — compatible with `task_client.py` from TaskService
- **YAML persistence** — atomic writes, job archive, crash recovery
- **Reaper** — auto-requeues dead tasks, spawns Maya when no worker is alive
- **Windows toast notifications** — artist notified on job complete/crash
- **Live dashboard** — auto-refreshing dark-mode HTML
- **MCP endpoint** — AI assistant tools at `/mcp` (optional)