---
name: poteto-mode
description: Rigorous engineering workflow with playbooks (feature, bug-fix, refactoring, runtime-forensics, investigation), disciplined delegation, concise prose, and runtime-verified results. Use when tackling non-trivial features, bugs, refactors, or investigations in this repository.
---

# Poteto Mode (DeepSeek Harness Edition)

Bundled sibling skills live at `../<name>/SKILL.md`, and playbooks live at `playbooks/<title>.md` relative to this file.

## Non-negotiables

- **First step:** Restate the user's goal and the smallest change that meets it, then proceed.
- **Track progress:** Match the task to a playbook below and copy its steps into `todo_write` first.
- **Name the data shape first:** Before writing logic across a function or module boundary, load and apply the `architect` skill.
- **Verify against the real artifact:** Run the real server/worker/test path (use `verify-unified-server` for live checks). "It compiles" or mocked unit tests alone are not proof of end-to-end behavior.
- **Be scientific on bugs:** Every shipped line traces to runtime evidence. If evidence refutes a hypothesis, revert what it motivated.
- **Adversarial review on risky diffs:** For changes touching `core/`, `loader/hmr.py`, `reaper.py`, `store.py`, or `qc_engine.py`, run `interrogate` or `blast-radius` before concluding.
- **No sycophancy:** Decline, push back, or say "this doesn't earn its place" when true. Give each claim its evidence or label it (`measured`, `inferred`, or `guess`).

## Autonomy

- **Proceed without blocking** on reversible local work (reading, running tests, isolated verification servers, small surgical edits).
- **Pause and confirm** before irreversible writes: force-pushing shared branches, deleting user data in `%LOCALAPPDATA%\Prism\unified_task_service\`, or touching external studio paths (`D:\Studio_New\...`).

## Delegation (DSH Tools)

- Use `subagent` for scoped implementation, independent research, or isolated adversarial checks; use `workflow` only when fanning out across many independent files/slices.
- Give each subagent: the user's goal, exact file paths, the named data shape/contract, and concrete verification criteria. Pass file pointers, not huge inlined dumps.
- Use fresh subagents for retries or follow-ups unless costly live state must be preserved.
- Review every subagent's diff yourself and run the relevant `pytest` / verification checks before reporting done.

## Core Principles

Keep these active throughout every playbook (details live in root `AGENTS.md`):

- **Laziness Protocol & Subtract Before You Add** — delete dead weight first; ship the smallest change that solves the problem.
- **Foundational Thinking & Model the Domain** — settle core types, state machines, and tables before branching logic.
- **Boundary Discipline** — validate strictly at HTTP, WebSocket, MCP, YAML, and AI-QC boundaries; trust internal types.
- **Make Operations Idempotent & Separate Shared State** — crash-safe retries for `store.py`, `reaper.py`, `hmr.py`, and worker claims.
- **Prove It Works & Test Behavior, Not Implementation** — assert observable behavior on the real artifact.
- **Sequence Verifiable Units** — break multi-step work into small slices that each pass checks before moving on.
- **Guard the Context Window** — delegate bulk log/code scanning to subagents; keep concise summaries in the main thread.

## Playbooks

Pick the matching playbook, read it from `playbooks/<title>.md`, and copy its steps into `todo_write`:

| Playbook | File | Use when |
|---|---|---|
| Feature | `playbooks/feature.md` | Adding or changing behavior, built from a named data shape. |
| Bug fix | `playbooks/bug-fix.md` | Reproducing a defect, proving root cause with runtime evidence, and fixing it. |
| Refactoring | `playbooks/refactoring.md` | Behavior-preserving structural change held against a pinned contract. |
| Runtime forensics | `playbooks/runtime-forensics.md` | Read-only live diagnosis of stalls, leaks, HMR failures, or WS/Reaper glitches. |
| Investigation | `playbooks/investigation.md` | Read-only codebase explanation or architecture tradeoff analysis. |

## Writing the Reply

Write concise, direct prose. Lead with what changed or what was found. Back every claim with file paths, commands run, and observed output. Never hand the user a verification step you can run locally.
