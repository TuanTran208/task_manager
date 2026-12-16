---
name: interrogate
description: Adversarial code or design review where independent reviewers try to break a change and only findings proven by running real code survive. Use for 'interrogate', 'adversarial review', 'stress test this code', 'challenge this', or before shipping risky changes to core/, loader/, reaper.py, store.py, or qc_engine.py.
---

# Interrogate

Adversaries try to break a change or a design. **A finding survives only when a real run proves it.** Report verified findings; do not silently apply fixes unless the user asks.

## 1. Frame

1. Identify the exact scope: what the user named, or the current `git diff` (staged + unstaged + untracked changes relevant to the task).
2. Restate the **intent** in your own words (what behavior the change is supposed to guarantee). Ask the user with `ask_user_question` only if intent is genuinely ambiguous.

## 2. Fan Out Adversaries

Spawn 2–3 focused `subagent` adversaries in parallel (e.g., `adversary-correctness`, `adversary-concurrency-state`, `adversary-security-boundaries`). If multiple model routes exist via `list_subagent_models`, assign different models across adversaries; if only one model is configured, differentiate them by attack angle.

Give every adversary:
- The scope (file paths / diff command) and restated intent.
- Strict instruction: **do not modify tracked project files** (keep any throwaway repro scripts in a temp folder and delete them when done, or run via `python -c` / `pytest` in temp paths).
- This brief:

> Break this change. Prove each finding with an actual run against the real code (a failing pytest case, a reproduction script, or command output showing wrong behavior). For a design/plan, run a small probe against the current codebase. Report each finding with: title, exact command, observed output, and expected output per the intent. Drop anything you did not prove by running — no style nits, naming opinions, or speculative "what ifs". "No findings" is a valid result.

## 3. Independently Verify

Rerun each reported finding's command yourself in the main thread:
- **Keep** the finding only if the command reproduces the failure AND the failure violates the stated intent.
- **Drop** anything that does not reproduce, relies on fake assumptions, or is outside intent.
- Merge findings that share the same root cause.

## 4. Output

- **Intent:** the restated contract.
- **Verified Findings:** for each surviving finding — title, `file:line`, exact command, observed output, how it breaks the intent, and which adversary found it. Write `No verified findings` if none survive.
- **Dropped:** count of dropped findings per adversary and brief reason.
