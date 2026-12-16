---
name: blast-radius
description: Find what a change could break somewhere else beyond grep before it ships, and prove the one safety fact by running real code. Use for 'blast radius of X', 'what could this break', or reviewing a small risky diff.
---

# Blast Radius

Find what a change breaks somewhere else before it ships. Listing callers is not the job — grep does that in a second. The job is finding the breakage grep will not show you and **proving** the safety claim with a real run.

## Don't Trust Your Own Writeup

A blast-radius writeup sounds convincing whether or not it is true. Find the one or two facts the change's safety depends on, push each as far down this ladder as is cheap, and state where you stopped:

1. You said so. *(Worthless on its own.)*
2. You pointed at the line (`file:line` or library source).
3. You walked the failure path step by step and showed it cannot reach.
4. **You ran it:** a script or `pytest` test calling the real code that fails loud if you are wrong.
5. **You ran it in the live app** (via `verify-unified-server`).

## Steps

1. **Read the full change:** diff, symbols added/changed/deleted, and behavioral changes the diff does not spell out.
2. **Find the one fact it is safe because of.** Most risky-looking edits depend on one core invariant (e.g., "`ctx.on_dispose` always unwinds routes in LIFO order even when `apply()` raises", or "`maya_worker.py` still imports stdlib only"). Focus here first.
3. **Look where grep stops.** Check:
   - Wire formats & REST/WS JSON payloads consumed by `frontend/app.js`, `frontend/qc-studio.js`, `maya_worker.py`, `submit_job.py`, or Prism plugins.
   - YAML serialization (`store.py`, `workers.yml` int vs str PID keys, `entries.yml`).
   - Async timing: Reaper 5s loop, `Fiber` `INACTIVE → LOADING → ACTIVE → UNLOADING → FAILED` drainage, `HMRController` module eviction/rollback.
   - QC AST safety (`validate_qc_source`) and `StaleDryRunError` SHA-256 hash checks.
4. **Be honest about each risk.** Separate **Confirmed Risks** (likelihood, impact, `file:line`) from **Cleared** items (what you checked and why it is safe).
5. **Prove the one fact.** Run a concrete command, script, or `pytest` check against the real code and report the observed output.

## What to Hand Back

- **What changed:** including non-obvious side effects.
- **The one fact it is safe because of:** state it, which ladder step (1–5) you reached, and the proof output (or mark `unproven`).
- **Risks:** failure mode, `file:line`, likelihood/impact, and repro/proof.
- **Cleared:** what you checked and why it is safe.
- **Cheapest guardrail:** the smallest test or check to keep before shipping.
