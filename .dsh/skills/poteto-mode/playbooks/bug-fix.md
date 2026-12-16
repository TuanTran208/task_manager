### Bug Fix Playbook

**You own the diagnosis and verification.** Be scientific: every shipped line must trace to runtime evidence. Speculative "might help" guards do not ship; if evidence refutes a hypothesis, revert what it motivated.

1. **Reproduce on the matching surface.** Drive the real app (`verify-unified-server`) or a minimal local script/test until the defect fires. Only ask the user to reproduce if a boundary you cannot access (e.g., live Maya viewport) blocks it, after exhausting local reproduction.
2. **Binary-search the root cause.** Form competing hypotheses, pick the split that eliminates the most problem space, inspect runtime state/logs, and rule hypotheses out until one mechanism survives with direct evidence.
   - If two fixes sharing one premise fail, stop and test the premise directly.
3. **Write a failing regression test first (`tdd`).** When there is a cheap local `pytest` path, lock down the broken behavior so it fails before your edit and passes after.
4. **Plan and apply the smallest root-cause fix.** If the fix crosses a module/function boundary, apply `architect` first. Fix the first place the system went wrong; add a guard only when the state it handles is legitimate.
5. **Verify on the same surface.** Confirm the original repro and regression test now pass, and run nearby tests (`pytest` + `verify-unified-server` if runtime behavior changed).

**Reply:** What was broken, root cause with `file:line`, the fix, and verbatim failing-before / passing-after evidence.
