### Runtime Forensics Playbook

**Read-only diagnosis.** Instrument or inspect the live process instead of theorizing from source. Deliverable is a cited diagnosis, not a fix.

1. **Capture the live signal on the matching surface.** Start an isolated server (or inspect the active one via `verify-unified-server` Doctor) and collect real artifacts: `service.log`, `/plugins` Fiber snapshots, `/workers` / `/clients` responses, WebSocket frames, or Python profiler/tracemalloc output.
2. **Reduce to the smoking gun.** Isolate the exact loop, lock, leaked task, stale hash, or stuck Fiber state. Offload parsing of large logs or traces to a `subagent` so the main context stays focused.
3. **Prove the mechanism.** Confirm the hypothesis with a targeted probe script or temporary diagnostic instrumentation before trusting it. Remove any temporary instrumentation afterward.
4. **Map back to source.** Cite the exact `file:line`, symbol, and runtime evidence.

**Reply:** Signal captured, reduced finding, mechanism proof, `file:line` root location, and evidence paths. Hand off to `bug-fix` once the cause is confirmed.
