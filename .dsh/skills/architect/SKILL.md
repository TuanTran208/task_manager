---
name: architect
description: Sketch types, signatures, and module boundaries before writing code that crosses a function or module boundary. Use for 'architect this', 'design this', or non-trivial changes where jumping straight to code risks locking in the wrong shape.
---

# Architect

Before writing code, trace every system the change touches, then sketch **two distinct shapes** for it (data structures, types/schemas, function signatures, and module boundaries). Pick the one where:

1. Each piece of state has **one clear owner**.
2. Each operation has **one way to do it**.
3. Callers need to know the **least** about internals.
4. Boundaries (`REST`, `WebSocket`, `MCP`, `YAML store`, `AI QC AST`) validate external data once so internal code stays clean and typed.

Redesign instead of patching if workarounds are starting to repeat.

## Output Before Coding

State concisely:
- **Touched boundaries:** files, plugins (`PROVIDES` / `INJECT`), wire formats, or Maya worker contracts affected.
- **Two candidate shapes:** brief comparison (types, state ownership, failure modes).
- **Chosen shape and why:** name the data shape and lifecycle/disposal contract (`ctx.on_dispose`, YAML atomicity, idempotency) before editing any implementation file.

For a contested or high-risk design, follow up with the `interrogate` or `blast-radius` skill before committing to it.
