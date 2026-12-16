---
name: tdd
description: Failing-test-first bug fix workflow when the bug has a fast, cheap local pytest path. Use when the user asks for TDD, a regression test, or when fixing a bug in unified_server with a clear unit/integration test target.
---

# TDD Bug Fix

When fixing a bug with a clear, cheap local test path (`unified_server/tests/`), make the broken behavior executable **before** editing production code. The goal is a focused regression test that fails before the fix and passes after.

Skip forcing a new test if it would require brittle mocks, broad fixture churn, or live Maya infrastructure for a tiny fix — use the closest real verification (`verify-unified-server` or a focused repro script) instead. Prefer no new test over a bad test.

## Workflow

1. **Understand the bug:** intended behavior, actual behavior, affected path, and smallest observable reproduction.
2. **Choose the narrowest executable check:** add to the closest existing test file in `unified_server/tests/` (`test_core.py`, `test_loader.py`, `test_store.py`, `test_reaper.py`, `test_qc_workflow.py`, `test_server_plugins.py`, `test_mcp.py`, `test_config.py`, `test_spawner.py`).
3. **Write the failing test first:** assert observable behavior, not internal implementation details.
4. **Run the new test before fixing:**
   ```powershell
   .\.venv\Scripts\python.exe -m pytest tests/<file>.py -k <test_name> -v
   ```
   Confirm it fails for the **exact intended reason**. If it passes or fails for an unrelated reason, fix the test before touching production code.
5. **Apply the smallest production fix** that satisfies intended behavior while preserving nearby contracts.
6. **Rerun the regression test and nearby tests** to confirm green.

## Guardrails

- Never change an existing test just to match buggy production code.
- Never weaken assertions unless the intended contract genuinely changed.
- Make flaky/timing bugs deterministic (inject clocks, use isolated `tmp_path` stores, disable live spawner).

## Final Report

Report concrete evidence:
- Failing-before test command and the failure output it produced.
- Passing-after test command and nearby suite results.
- If a failing-before test was impractical, explain why and show the closest executable regression check used instead.
