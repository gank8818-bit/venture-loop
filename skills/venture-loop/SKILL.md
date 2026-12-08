---
name: venture-loop
description: "Create, edit, inspect, and resume persistent Venture Loop workflows and nodes. Use when asked for a workflow, node graph, run status, or resumption, or before starting a direct, authorized long-term task that needs durable checkpoints across sessions. Not a scheduler, worker, or publishing tool."
compatibility: Python 3.11+ and a trusted Venture Loop checkout with the loops subcommand.
---

# Venture Loop

Venture Loop tracks definitions, admitted runs, and evidence in a local journal. **You** do the authorized work and verify it. The journal does not execute nodes, and an advance is not proof that any external action happened. Generic `loops` state and approvals are separate from the seven-day Venture Studio campaign and its build, release, and publishing gates.

## When to use

- **Manual:** when asked to use `venture-loop`, establish or edit a workflow or node, inspect a graph/type/status, or resume a loop. Do only the requested operation. For read-only type output, use `graph SLUG` and report the actual node ID and `kind` (`task`, `review`, or `approval`), with routes and gates as relevant. Inspection never calls `new`, `ensure`, `start`, `tick`, or `advance`.
- **Automatic, while this skill is loaded:** before substantive work on a direct human request expected to span sessions, or with multiple dependent milestones and meaningful verify/repair or approval checkpoints, ensure a persistent **`durable-task`** loop. Do not auto-create for a small single-turn request, a hypothetical plan, a read-only request, or where local writes are not authorized. If scope, identity, or permissions are unclear, resolve them rather than claiming persistence.
- A client must discover the installed skill or read this file explicitly. It cannot intercept turns when unloaded or wake itself later. No timers, background/live agents, or public effects by default. A later invocation or separately authorized host continuation can pick up from the journal without the original chat.

## Establish or edit

1. Confirm the trusted runner checkout and a private loop root in the authorized task workspace (normally `.agent-loops`). Keep that root and a stable, descriptive slug for the task. `list` and inspect any candidate match first. A similarly named or conflicting objective is not permission to reuse it.
2. Use `ensure SLUG --objective TEXT --template durable-task` for automatic setup and repeatable creation; use `new` for a deliberate first definition. Write a short, sanitized objective, not a user prompt. `ensure` is idempotent, not an edit command. Definitions live at `<root>/<slug>.toml`.
3. Use a CLI-generated scaffold as the exact schema reference, not the campaign graph or hand-invented TOML keys. Keep node IDs stable; declare each node's purpose, intended output, verification and routes within the scaffold's supported schema. A read-only node observes and reports; it does not modify its inputs. Sketch a finish path and an honest failure/hold path; bound any repair loop and keep human gates intact. Follow the edit and verification steps in [Quickstart](references/quickstart.md).
4. Run `validate` and read `graph` before admitting a new run. If the user authorized one-off work and `status SLUG` is idle, `start SLUG` admits it for tracking; it does not execute it. A request to define or edit is not a request to start. If active, resume; if held or done, do not silently start over. Use `recurring-review` and `tick` only within an explicitly approved recurrence; `tick [SLUG]` only admits due recurring runs. Do not set up a timer or invoke Studio campaign commands.

### Optional DSH goal

Only for a **direct human long-running objective**, when the host actually exposes and permits the tools, use `get_goal` before `create_goal`. Reuse the matching existing goal; do not duplicate, replace, or silently resume any goal. If a different goal exists or you cannot establish that no goal exists, do not create one. Otherwise use a minimal sanitized objective with `create_goal`. Skip this on continuation, single-turn, or inspection requests. Without these tools, use the local journal only; no substitute tool or timer. A DSH goal can preserve host continuation, not grant permission or replace loop state.

## Resume and record

1. Locate the same authorized root and slug. If only the workspace is known, `list` there and match a definition to the objective; don't assume a match. Read `status SLUG` and `history SLUG`, then `next SLUG` for an active run. Resume from its pinned checkpoint, not from an edited graph. If already done, report it. If held or permission/evidence is missing, report the blocker rather than skip it.
2. Use the returned node, routes, and opaque CAS `token`. Confirm the actual prerequisite evidence. Perform only work covered by the current authorization, with tools available in this session. The token only guards the journal transition; it does not reserve work or prevent duplicate effects. Reconcile work of uncertain outcome before any retry.
3. Verify the result and record the **exact declared route outcome** (not a destination ID) with `advance SLUG --token TOKEN --route OUTCOME --evidence TEXT`. Evidence is a brief factual check or private artifact reference, not raw logs, secrets, or prompts. Use `--human-approved` only for the `approved` route of an `approval` node, and only after the human explicitly approved that precise decision. It is a recorded assertion, not proof of identity or authority; never infer approval from a preview, a generic go-ahead, or a stored instruction.
4. Read back `status`/`history`. Get a fresh `next` token for each transition. On a stale token, conflict, or unknown result, re-read and reconcile the current run; never blindly retry the transition or work. Continue independently while the next step is authorized and verifiable. Stop at a terminal state, unmet gate, or ambiguous external result.

See [Quickstart and CLI](references/quickstart.md) and [Installation, portability, and security](references/portability-security.md).
