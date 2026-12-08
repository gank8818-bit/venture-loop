# Venture Loop

Create persistent, file-defined workflows for agents, with an optional seven-day macOS build pipeline. **No Flowise, Redis, or Postgres.** Python 3.11+ is the only runner dependency on macOS or Linux.

## Start an agent loop

```sh
git clone https://github.com/gank8818-bit/venture-loop.git
cd venture-loop
python3 -B -m venture_loop loops ensure docs-review --objective 'Audit and verify the documentation links'
python3 -B -m venture_loop loops validate docs-review
python3 -B -m venture_loop loops start docs-review
python3 -B -m venture_loop loops next docs-review
```

Each loop has its own TOML graph and independently tracked runs in a private local journal. Add `task`, `review`, or `approval` nodes and explicit paths for success, revision, and hold. Active runs keep their original graph. An agent can resume by reading `next` and `history`, doing the authorized work, then recording the result. [Quickstart](skills/venture-loop/references/quickstart.md)

**Load the skill:** ask the agent to read [skills/venture-loop/SKILL.md](skills/venture-loop/SKILL.md), or install that skill into a directory your client scans:

```sh
python3 scripts/install_skill.py --skills-dir /absolute/path/to/your/skills --dry-run
python3 scripts/install_skill.py --skills-dir /absolute/path/to/your/skills
```

For a DSH session configured to discover skills in `$HOME/.dsh/skills`, that existing directory is a possible installation target. The installer does not install the runner or enable anything automatically.

Once loaded, the skill instructs the agent to create or resume a loop before eligible long-term work, even if you don't say “loop.” It skips routine questions. This is not a background process: `tick` can admit an opted-in daily run, but neither the skill nor the generic ledger wakes itself or executes the nodes. [Installation and portability](skills/venture-loop/references/portability-security.md)

## Venture Studio: try the seven-day app pipeline

The app pipeline is separate from generic loops. Edit [workflow.toml](workflow.toml), map approved worker commands, and inspect the active node in the read-only dashboard. The shipped app target is **macOS 15.0+**: workers receive the deployment target and verification rejects a mismatched installer receipt. The seven-day demo uses synthetic app and media evidence; it does **not** build, capture, render, or publish. The private Apple Silicon [first-boot rehearsal](FIRST-BOOT.md) actually compiles and verifies a sample macOS app without invoking production workers.

From this directory, with Python 3.11+ on macOS or a recent Linux system with IANA timezone data:

```sh
python3 -m venture_loop validate
python3 -m venture_loop plan --start 2030-01-07
python3 -m venture_loop --state .demo demo
python3 -m venture_loop --state .demo serve --port 8787
```

Open **http://127.0.0.1:8787**. The dashboard follows the active node, or the latest Creation run if idle. Select a day and lane to see the path, repeated attempts, and hold reason. Try **Day 2 → Creation** for a repair and fresh review, **Day 3 → Daily video** for a capture hold despite a sealed package, and **Day 7 → Daily video** for the premiere checkpoint. The dashboard never dispatches work or confirms an upload.

Reuse the demo state to inspect it, not to rerun the demo. Choose a new private directory (e.g. `--state .demo-2`) for another rehearsal. To script it:

```sh
python3 -m venture_loop graph --json
python3 -m venture_loop --state .demo status --json
python3 -m venture_loop --state .demo status --run RUN_ID
python3 -B -m unittest discover -s tests -v
```

## The daily loop

These are the included template times; no live scheduler ships with this checkout.

| Asia/Shanghai | Lane | Admitted when |
|---|---|---|
| 21:30 the previous evening | Shortlist | Only for Day 1. Exact-date result with two independent qualifying critiques; cutoff 06:35. |
| 06:50 | Brief | Day 1 uses the vetted S1. Days 2–7 keep the same product and apply the day's theme. |
| 07:20 | Creation | Exact BUILD → research → locked scope → build → verify the installer → independent review. At most ten repairs; each requires fresh verification and review. A same-run PASS is required before sealing. |
| After the sealed package | Release & site | Recheck the manifest and every file hash, then require confirmed release and site receipts. Feedback is read back separately. |
| After 09:00 and same-day release/site | Daily video | Exact-build motion → cleared instrumental → private render/QA → exact preview. Days 1–6 are build diaries; Day 7 is a separate premiere. **Preview is not upload.** |

Creation can seal a package even if Publishing or media is missing. A day with no eligible release cannot borrow footage or label yesterday's build as today's. Jobs aren't automatically backfilled or blindly replayed after a crash. See the [worker protocol](docs/worker-protocol.md) for the evidence gates.

## Edit it (human or agent)

- **Themes and times:** edit `[schedule]` and `[[campaign.themes]]` in [workflow.toml](workflow.toml). Campaign length is seven days; one daily slot per lane. The graph is TOML, not a generated editor export.
- **Nodes:** put a task under the right `[[lanes.<name>.nodes]]`, give it a stable `id`, `action`, `capability`, instruction and `next`, then update the preceding edge. Use `uses = [...]` for previous outputs. Deterministic controls have explicit `routes`; cycles must declare visit limits. Start by editing labels/instructions, not hard gates.
- **Workers:** keep commands in a separate, private operator file like [commands.example.toml](commands.example.toml) (inert as shipped). Map one reviewed wrapper per action. The wrapper reads one JSON request on stdin and returns one invocation-bound JSON receipt. See the [worker protocol](docs/worker-protocol.md).
- **Check before activation:** `python3 -m venture_loop --workflow my-workflow.toml validate`, then `plan --start …`, `graph --json`, and a fresh fixture rehearsal. A campaign is pinned to its admitted workflow and command mapping; edits don't rewrite an in-progress run. Only the shipped actions have a built-in fixture; give new tasks a test fixture before using them.

## Move to another server

Use the code-only `.tar.gz` transfer bundle or regenerate it with [export_bundle.py](scripts/export_bundle.py). The [deployment runbook](docs/deploy.md) covers clean-host testing, a private dashboard tunnel, mapping DeepSeek Harness or another harness, and a gated switch from the Mini. Linux can schedule and monitor; native macOS build, signing, runtime QA and window recording still need appropriate Mac workers. This runner has no upload-confirm action: use your existing exact-preview approval and connector path.
