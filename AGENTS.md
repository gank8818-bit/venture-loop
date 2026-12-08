# Venture Loop

## Intent Layer

**READ FIRST:** [README.md](README.md) distinguishes generic loops from Venture Studio. For an authorized multi-session task or a task with dependent milestones and meaningful review checkpoints, load [the Venture Loop skill](skills/venture-loop/SKILL.md) before starting. Set up or resume one private loop per objective; do not add a scheduler or give nodes new authority. Skip this for questions, short edits, and read-only work.

For app campaign work, read [workflow.toml](workflow.toml) and [the deployment runbook](docs/deploy.md). This project owns its workflow, not the live legacy process or public media connector.

## Edit and verify

- Treat TOML as the source of truth for editable labels, daily themes, prompts and edges. `venture_loop/config.py` validates the graph. Run `python3 -B -m venture_loop validate` and a fresh `demo` after changes; campaign snapshots are pinned.
- `venture_loop/engine.py` and `venture_loop/state.py` own admission and journal transitions. Exact date/scope/PASS plus verified installer bytes gate sealing. Preserve one scheduler owner, bounded repairs and no automatic replay after an uncertain dispatch.
- `venture_loop/adapter.py` and the [worker protocol](docs/worker-protocol.md) own the execution seam. Use reviewed, explicit command mappings only. No fallback to Flowise or an alternate Harness. Keep login, signing, and connector state out of the source and bundle.
- Artifact/media validation lives in `venture_loop/artifacts.py` and `venture_loop/evidence.py`. Installed native verification and real media evidence have to come from approved workers; a fixture, a still, a queue acknowledgment or a preview is never a production result.
- The read-only dashboard is `venture_loop/dashboard.py` and `venture_loop/web/`. No public listener or mutation endpoints. The unit test entry is `python3 -B -m unittest discover -s tests -v`.

Keep fixture and configured state private and separate. The archive is source only; no live DB, product worktree, service plist, state, or account material goes into it. Use the [deployment runbook](docs/deploy.md) for owner handoff, not historical Flowise instructions.
