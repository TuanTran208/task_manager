For a background task tracking website based on the **Studio Task Manager** architecture in `README.md`, your design should prioritize **clarity, real-time visibility, and crash-resilient control** while minimizing cognitive load and interaction cost.

### 1. Core Values for the Task Manager
Based on `README.md`, your interface should reflect these foundational values:
*   **Local-First & Crash-Resilient Reliability:** The backend relies on atomic YAML persistence, a 5-second Reaper loop for lease expiry and stall detection, automatic requeuing of dead tasks, and process liveness checks. Your UI should make this resilience visible—users should never wonder if a task is stuck or lost.
*   **Artist-Friendly First, AI-Ready Optional:** The interface must work cleanly as a direct, practical tool for humans first, while optionally exposing status for the FastMCP (`/mcp`) AI integration.
*   **Real-Time Push Over Manual Refresh:** Because the server supports WebSocket push (`/ws`) alongside HTTP polling, the UI should update job states live rather than forcing users to reload.

---

### 2. Key Keywords & Domain Vocabulary
Use **consistent vocabulary** across every screen, button, and badge so users never have to guess what a term means. Organize your UI around the exact concepts from `README.md`:

*   **Task Lifecycle States:** `Pending`, `Running`, `Done`, `Failed`, `Cancelled`, `Stalled`, and `Archived`.
*   **Core Entities:**
    *   **Jobs & Tasks:** A **Job** (e.g., a batch of shots) composed of individual **Tasks**.
    *   **Workers / Connected Clients:** Live DCC applications (Maya, Prism, Unreal Engine, Blender, Python) tracked via PID liveness and heartbeats.
    *   **Task Types:** Cataloged handlers such as `playblast` or `fbx_export` driven by schemas (`GET /task_types`).
    *   **Reaper & Spawner:** Background monitoring, lease renewal, and auto-spawning (`VsRunner.bat`).
    *   **Output & QC:** Returned artifacts such as `output` paths and `qc` flags.

---

### 3. Essential UI Components to Include

#### A. System Health & Worker Status Bar (Top Header)
*   **What it shows:** Live service status (`/health`), online worker count, ConnectedClient registry (`/clients` and `/workers` with live PID checks), and whether `/mcp` is enabled.
*   **UI/UX Rules:** Place high-priority status at the top of the interface. Use **system colors**—Green (healthy/online), Amber (warning/stalled), Red (error/offline)—and always pair colors with **icons or text labels** so color-blind users can read them.

#### B. Schema-Driven Job Submission Form
*   **What it does:** Lets users submit new jobs (`POST /jobs`) dynamically using the fields from `GET /task_types`.
*   **UI/UX Rules:**
    *   Use a **single-column form layout** with labels stacked directly above inputs to maintain downward momentum.
    *   Apply **Good Defaults** (e.g., pre-filling project/Maya settings from config) to avoid blank-slate friction.
    *   Use **Progressive Disclosure** to hide advanced parameters or environment overrides behind an expandable section.
    *   Keep the primary **Submit Job** button enabled and **validate on submit** rather than using low-contrast disabled buttons.

#### C. Scoped Search, Filters & Pagination
*   **What it does:** Helps users navigate persistent job history (`GET /jobs?limit=50`).
*   **UI/UX Rules:**
    *   Include **Search Filters** for status (`Pending`, `Running`, `Failed`, `Done`), task type, and worker, displaying selected filters as **inline tags** with a clear **"Clear filters"** exit.
    *   Add **Autocomplete** on the search bar to jump directly to a Job ID or shot name.
    *   Use **Pagination** (or a "Load more" button) instead of unbounded infinite scroll so users can easily bookmark, compare, or locate specific historical jobs.

#### D. Job Board (Cards or Structured Table)
*   **What it shows:** Job ID, Task Type, Status badge, timestamp/duration, output path, and row-level actions (`Retry Failed`, `Cancel`, `Delete`).
*   **UI/UX Rules:**
    *   **Clean Grouping & Alignment:** Group rows using proximity and continuous lines rather than heavy nested borders. **Left-align text** for scannability and use **numerals** for counts, durations, and ports.
    *   **Badges vs. Buttons:** Style status indicators (`Pending`, `Running`, `Done`, `Failed`) with a rounded shape and lighter background so they are clearly non-interactive and don't compete with action buttons.
    *   **Button Hierarchy & Fitts's Law:** Keep actions right next to the job they affect, with at least **48pt × 48pt** target areas and **16pt** spacing between buttons. Use a **secondary button** for `Retry Failed` and a **tertiary button** with confirmation **friction** for destructive actions like `Cancel` or `Delete` (`DELETE /jobs/{job_id}`).

#### E. Job & Task Detail Panel (Inline Expansion or Drawer)
*   **What it shows:** Full job and task breakdown (`GET /jobs/{job_id}`), error logs, and output paths.
*   **UI/UX Rules:** Avoid disruptive cascading modals; use **inline expansion** (accordions) or a dedicated detail view. Make the layout **unbreakable** for long file paths and error logs—allow text to reflow or **crop in the middle** rather than truncating the filename at the end.

#### F. Real-Time Activity Feed & Toast Notifications
*   **What it shows:** Live WebSocket events (`/ws`) such as task claims, Reaper stall recoveries, auto-spawns, and completions.
*   **UI/UX Rules:** Present the **Activity Feed** in chronological order with scannable event summaries (*what happened* + *which job/worker*) and relative timestamps (e.g., "2m ago"). Pair critical state changes (job completed or failed) with transient **Toast / Snackbar notifications**.

🗺️ Want me to sketch a wireframe layout or component hierarchy mapping these sections onto a responsive 12-column grid for your `/dashboard` page?