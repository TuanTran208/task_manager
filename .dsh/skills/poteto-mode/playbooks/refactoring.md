### Refactoring Playbook

**Structure changes; behavior does not.** If cleanup reveals a bug or missing feature, split it out and ship the structural change first against the pinned contract.

1. **Pin the behavior contract first.** Trace the subsystem and confirm existing `pytest` tests cover observable behavior; if coverage is missing, add a characterization test before moving code. Type checks and lint are not a pin.
2. **Name the missing structure.** Reshape only when it deletes branches, eliminates invalid states, or lowers reader load. Keep boring, local code as-is.
3. **Settle the target shape (`architect`).** Name the module layout, types, and call graph before editing.
4. **Subtract before you add.** Delete dead code, collapse one-caller wrappers, and drop redundant validators first. Revert speculative cleanups that do not earn their keep.
5. **Move in small, green steps.** Keep the pin passing after each slice. When reshaping an internal API, migrate every caller and delete the legacy API in the same wave — no throwaway shims. Spot-check string/config/route references after renames.
6. **Prove equivalence on the real artifact.** Run `pytest` and, for server/plugin/worker reshapes, `verify-unified-server`.
7. **Check reader-load delta.** If the result is not easier to trace than before, revert it.

**Reply:** What structure changed, the pin held against it, equivalence proof, reader-load delta, and anything intentionally left untouched or reverted.
