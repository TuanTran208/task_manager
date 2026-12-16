### Feature Playbook

**You own the design. Plan, review, verify.** Delegate scoped implementation when helpful; stay in the lead.

1. **Trace the affected subsystem.** Read the entry points, data models, and tests that the feature touches.
2. **Shape the design (`architect`).** Name the data shape, state transitions, and module boundaries before writing code. Keep state single-owner and callers simple.
3. **Write the throughput checkpoint** as four `todo_write` items (mark `n/a: <reason>` if a dimension genuinely does not apply):
   - **Blocking first steps:** Gates that must land before parallel work.
   - **Independent workstreams:** Disjoint files/layers that can proceed in parallel.
   - **Shared mutable state:** Prefer separating targets; serialize only for real invariants.
   - **Smallest safe decomposition:** Name why one worker or N workers is best.
4. **Implement in small verifiable units.** Keep edits surgical. Preserve `maya_worker.py`'s stdlib-only invariant and `ctx.on_dispose(...)` cleanup contracts on plugins.
5. **Verify on the matching surface.**
   - Run targeted + full `pytest` in `unified_server/`.
   - Run live end-to-end checks via `verify-unified-server` when routes, workers, WebSockets, Reaper, or QC plugins changed.
   - "Inconclusive" or wrong-surface checks are not a pass.
6. **Stress-test risky diffs.** Run `blast-radius` or `interrogate` if the change touches `core/`, `loader/`, `reaper.py`, `store.py`, or `qc_engine.py`.

**Reply:** What you built, the design choice and why, the verification commands and observed results, and any open decisions.
