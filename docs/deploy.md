# Transfer, rehearse, and cut over

No remote action is required for the first rehearsal. Use the target server's ordinary deployment account; do not reuse archived passwords or copy the old `.env` or home directories. **Do not activate two schedulers against the same product, release repository or media account.** A local SQLite lock cannot protect another host.

## 1. Start from code only

Clone the reviewed source into a fresh directory, or transfer a source bundle over your approved deployment path and verify the supplied checksum before extraction. Run from the checkout root. It requires Python 3.11+, the system IANA timezone database, and a **local filesystem** supporting SQLite WAL, `flock`, and exclusive rename (`renameatx_np` on macOS, `renameat2` on Linux). Avoid NFS/shared volumes; failures hold rather than risking a duplicate package. The macOS runner was exercised locally; re-run the tests on your Linux distribution/filesystem if that's the target.

```sh
git clone https://github.com/gank8818-bit/venture-loop.git
cd venture-loop
python3 -B -m unittest discover -s tests -v
python3 -B -m venture_loop validate
python3 -B -m venture_loop --state "$HOME/.venture-loop-shadow" demo
python3 -B -m venture_loop --state "$HOME/.venture-loop-shadow" serve
```

A Linux server can run the clock, journal, dashboard and non-Mac workers. Building/signing `.dmg` releases, checking each runtime slice and recording a real installed Mac app still require provisioned macOS worker(s), signing identity, supported capture and the correct permissions. Where a Mac worker is remote, the command adapter is a **local reviewed client** to that worker. Have it authenticate both ways, pin host identity, bind the exact invocation and deadline, fence capabilities, and copy verified outputs into the local attempt directory before receipt. Mounting a Mac filesystem or connecting via SSH alone is not proof of any of those gates.

To monitor remotely, leave the dashboard bound to loopback. From your machine:

```sh
ssh -N -L 8787:127.0.0.1:8787 YOUR_STUDIO_SERVER
```

Open `http://127.0.0.1:8787`. The dashboard has no public authentication surface; do not put it on a public address or expose it through an unauthenticated proxy.

## 2. Wire and verify private workers

1. Pick the dedicated runtime account and directories. Start a **fresh configured journal**, not the fixture journal. Keep both outboxes unwatched by the legacy Publishing service. Use `0700` for state and `0600` for private configuration; provision secrets separately. Never run as root. See the [worker protocol](worker-protocol.md) for each required checkpoint.
2. Copy `commands.example.toml` to a private config and map one trusted script per action. Start with an isolated worker account/repository, read-only probes and private staging; no production release/site or public credentials. Compare the configured mapping with `python3 -m venture_loop --commands /private/path/commands.toml validate` before enrolling. `unmapped_actions` identifies intentional holds. Pin worker **code/version and credentials** separately: the runner pins the mapping file bytes, not the binaries, environment values or remote state.
3. Use one approved harness profile per capability and a fresh reviewer/critic. The wrapper must validate provider finality, tool receipts, read/write scopes, and artifact checks. Do not use a generic alias with silent fallback or reuse another scheduler's run authority. The same worker contract applies across harnesses.
4. Privately demonstrate an actual answer, read-only evidence check, scoped build, independent verification/review, and package readback. For media prove exact-build motion on the approved window path, silence, soundtrack clearance, encoded QA, and preview/no submission. The default code and fixtures do **not** supply those host tools or accounts.

Provision settings with absolute paths and verify them before scheduling. Enrollment is explicitly for a future campaign date in the workflow zone (enroll before the previous evening's shortlist window for a natural run):

```sh
python3 -m venture_loop --state "$HOME/.venture-loop-live" \
  --commands "$HOME/.config/venture-loop/commands.toml" start --mode configured --date YYYY-MM-DD
# read back admission and exact worker mapping, without starting a different day's work
python3 -m venture_loop --state "$HOME/.venture-loop-live" status --json
```

The long-running state is the private directory: `journal.sqlite3` and its WAL sidecars, `products/`, `work/`, `outbox/releases/`, and STOP. Use a SQLite-consistent backup (or stop all ticks and copy the drained directory). The normal transfer tarball contains **none** of this. Never copy an active directory verbatim to arm a second worker. Existing production releases are archival inputs, not jobs to replay here. New producers use a new run ID and a new `vlv-…` media ID; any legacy receiver integration must use an explicit one-to-one mapping, never let both queues own the same work.

## 3. Schedule one owner and keep controls private

After the private rehearsal, call `tick` once a minute from a **single** launchd job/systemd timer/cron entry under the chosen account. `tick` uses Shanghai clock internally; the scheduler's host timezone is irrelevant. A tick runs jobs in process until a checkpoint or terminal hold; a concurrent tick using the same state dir returns `busy` without dispatch. This is a single-host pilot, not an HA queue. No retrospective job starts for past dates. There is no scheduler installation in the bundle.

Example scheduler command (replace the paths with the destination's absolute paths, run from the extracted directory):

```sh
/absolute/path/python3 -B -m venture_loop --state /private/venture-state \
  --commands /private/commands.toml tick
```

CLI `stop` sets a persisted latch and signals running command wrappers via that file (the runner bounds/terminates the local group). It cannot undo a remote release or cancel a request the remote host already accepted: **reconcile the exact id** before doing anything else. `unstop --confirm` only clears the local latch; it has no relation to Zavora's desktop STOP. Interrupted attempts are held, not replayed. After independently checking an unknown external effect, `acknowledge --run RUN_ID --note 'what was reconciled'` records the operator attestation, not a new retry or approval. Do not edit SQLite rows to rerun a node. Record an app or video missing the day honestly rather than borrowing an older package.

## 4. Production switch (only after private acceptance)

- Choose an approved maintenance window and a **new Day 1**. Inventory the old scheduler, release intake, media workers, publishing jobs, and active invocations. A historical snapshot is not current authority.
- Back up the exact preimages privately. Drain and disable only the overlapping jobs; verify that no old watcher or pending reservation can act on the new product. Leave unrelated services untouched.
- Only then enable reviewed release/site mappings and the fresh campaign. Scope publishing to the exact approved package. Verify the first scheduled run, package digest, release/site readback, and exact preview. Human approval and connector confirmation remain outside Venture Loop; a preview receipt is never upload evidence.
- On uncertainty, set STOP on the new owner, reconcile active jobs and verify bytes/release/preview state. Restore the old owner's enrollment only once schedulers and pending effects are accounted for; do not replay an uncertain release, re-arm an expired capture pilot or re-submit a public post.
