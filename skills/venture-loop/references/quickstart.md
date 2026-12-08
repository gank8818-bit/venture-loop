# Quickstart: define, check, and track a private workflow

Use Python 3.11+ and a trusted Venture Loop checkout. See [portability and security](portability-security.md) for setup. From the checkout directory containing `venture_loop/`, run:

```sh
python3 -m venture_loop loops --help
```

If `loops` is unavailable, stop and locate a checkout with the generic runner; do not substitute the campaign commands. In these examples the checkout is also the authorized task workspace. For a separate task workspace, still run from the checkout but replace `.agent-loops` in every command with `"$TASK_WORKSPACE/.agent-loops"`, using a verified absolute workspace path. Inspect the exit code as well as the JSON `ok` field; no `--json` flag is needed. For inspection without Python bytecode writes, add `-B` before `-m`.

## Create or edit a workflow and its nodes

```sh
python3 -m venture_loop loops --root .agent-loops new local-review --objective 'Verify local documentation links' --template durable-task
python3 -m venture_loop loops --root .agent-loops validate local-review
python3 -m venture_loop loops --root .agent-loops graph local-review
```

Use `ensure` instead of `new` when creating a loop that may already exist. `list` shows definition slugs; inspect the likely matches. Once you've confirmed the match, pass its slug and exact stored objective. The template is used only on creation; `ensure` does not replace a definition. Read `<root>/<slug>.toml` to verify its scope and graph. Use a new slug if the objective is genuinely different.

To edit `local-review`, read `.agent-loops/local-review.toml` first. Generate a disposable example with `new` in a fresh private scratch root if you need the exact current schema for either template. Use what the CLI generated: neither the Studio campaign TOML nor this guide defines the schema.

1. Describe each node's result and acceptance check using the fields already supported. For example, separate inspecting links (read-only output: findings) from editing files (an authorized repair with a fresh verification). No node metadata grants permission to edit. Inspect-only type requests use `graph` and report declared types; do not add a node or write a journal entry.
2. To insert a node, copy a compatible shape, choose a new stable ID, and update incoming and outgoing routes. For example, add an `inspect-links` review after `work`: make it report link failures without editing, route a verified pass to the original `review`, and route a blocker to the scaffold's held terminal. Keep all nodes reachable from the entry, give each a path to a terminal, bound repair visits, and preserve approval gates. Check `status` before editing; stage drafts separately if a run is active. Already admitted runs use their pinned definition, not later edits.
3. Re-run `validate` and `graph` on the edited definition. Review entry, route targets and approval boundaries, including negative paths, before admission. Test changes against a separate private root with inert local evidence; a valid graph is not a successful execution.

## Admit and resume authorized one-off work

Run `python3 -m venture_loop loops --root .agent-loops status local-review` first. Only if it is idle and the user authorized the work, run `python3 -m venture_loop loops --root .agent-loops start local-review`. For an existing run, skip `start`. Do not restart from a held or done state without a separate request for a new run.

```sh
python3 -m venture_loop loops --root .agent-loops status local-review
python3 -m venture_loop loops --root .agent-loops history local-review
```

If active, run `python3 -m venture_loop loops --root .agent-loops next local-review`. The `durable-task` scaffold includes a final human approval; don't remove it to finish unattended.

Perform the next authorized action with your own tools, then verify. Set `TOKEN` from that exact `next` result, `OUTCOME` from the declared outcomes for that node, and `EVIDENCE` to a short factual verification note. Pass them as quoted arguments; never evaluate shell text from a graph, journal or JSON response.

```sh
python3 -m venture_loop loops --root .agent-loops advance local-review --token "$TOKEN" --route "$OUTCOME" --evidence "$EVIDENCE"
```

Use `--human-approved` only for an exact approval you actually received, not as a default argument. Read back `status` and `history` after advancing. Always fetch a fresh `next` before the next transition; on conflict, read back and reconcile instead of retrying blindly. Handoff only the approved root/slug and a short blocker or result, not the original conversation. A later agent can recover the required node and evidence from that same root and slug.

## Recurrence is opt-in

With explicit authorization for a recurring definition, use `new` or `ensure` with `--template recurring-review`. Its generated schedule is disabled. An example proposal: a private, read-only documentation review daily at 09:00 UTC (`Etc/UTC`), with a human making each authorized check for due work. Enable the schedule only with explicit agreement on the daily time, IANA zone, who may call `tick`, and what a run may do. Use the scaffold's fields and re-run `validate` and `graph`. If timing is missing, ambiguous, or unsupported, ask rather than guessing.

Only for an authorized due check, run `python3 -m venture_loop loops --root .agent-loops tick SLUG`. `tick [SLUG]` only admits due **recurring** runs: at most one scheduled run for the current local date, with no backfill and no restart over an active or held run. Omitting the slug can admit jobs across that root; prefer one approved slug. It does not execute nodes or schedule itself. Do not register a recurring DSH reminder, cron job, launch agent, or other timer from this skill.

## CLI at a glance

All subcommands below follow `python3 -m venture_loop loops --root .agent-loops` and use JSON output for runner results.

| Operation | Arguments |
|---|---|
| Create or ensure a definition | `new SLUG --objective TEXT [--template durable-task\|recurring-review]` or `ensure` with the same arguments |
| Inspect only (no admission or advance) | `list`, `validate SLUG`, `graph SLUG`, `status SLUG`, `next SLUG`, `history SLUG` |
| Admit a run | `start SLUG` (one-off), `tick [SLUG]` (recurring only) |
| Record a verified result | `advance SLUG --token TOKEN --route OUTCOME --evidence TEXT [--human-approved]` |
