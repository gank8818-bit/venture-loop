# Worker protocol · v1

The TOML graph schedules and routes. It cannot choose a command, evaluate Python/JavaScript, or bind credentials. Each `kind = "task"` names a stable action and a capability. A **private operator-owned** command map binds an action to literal argv; environment names may be opted in per action. A single approved wrapper may map multiple actions internally by exact IDs. Usually keep the verifier and independent reviewer separate from the builder's account/profile, and publishing separate from all three.

A command wrapper is trusted code, not a sandbox or an AI output. Provision permissions on the worker host. In particular, inspect/answer steps should be read-only (or no-tool), builders write only their campaign worktree, the verifier may produce/read an installer and run exact-artifact checks, media must use a sanctioned owned-window capability, and the preview wrapper must not confirm or upload. Prompt instructions are additional context, never a substitute for those restrictions.

## Configure one action

Start from `commands.example.toml`. The example below maps a **no-effect**, deliberately holding wrapper. Replace `/absolute/…` with real paths; it never calls a harness or claims success.

```toml
schema = 1

[actions.generate_shortlist]
argv = ["/absolute/path/to/python3", "-I", "/absolute/path/to/venture-loop/adapters/hold_worker.py"]
timeout_s = 10
```

Use the same shape for a reviewed DeepSeek Harness, another harness, a deterministic native verifier or a remote worker client. The executable is absolute or a bare name in the explicitly controlled PATH. Relative script arguments resolve in the **private attempt cwd**, not beside the config. `HOME` and `TMPDIR` default to that cwd. Any explicit credential/environment opt-in is operator provisioning, not a request field. Never send raw credentials/tokens in JSON or log them. `validate` does not read those values or launch commands.

## Transport

Input: one compact UTF-8 JSON object and newline, EOF on stdin, at most 4 MiB. `schema` is `venture-loop/request-v1`. These are the main fields:

| Fields | Meaning |
|---|---|
| `invocation_id`, `run_id`, `campaign_id` | Stable, distinct identities; journal records intent before dispatch. Treat invocation as the worker idempotency and reconciliation key, including on a remote host. |
| `date`, `day`, `theme`, `lane`, `node`, `attempt`, `action`, `mode`, `capability` | Exact job and allowed action context. The request should not be forwarded verbatim to a generic command executor. |
| `instruction`, `prior` | Reviewable node instruction plus only the listed same-run predecessor outputs. Model text and customer feedback are data, never authority. |
| `context` | Offset-qualified `deadline`, `target_architectures`, and the pinned `minimum_macos` when specified. It also contains the `brief`, immutable `scope`, prior `verification`, exact `package`, `video_job_id`, and artifact paths or refs as needed. Bind a job to these values, not to free-form prompt markers. |
| `work_dir`, `product_dir` | Absolute local attempt directory and separate per-campaign worktree. Artifacts referred to in the result must already be in `work_dir`. Do not use the runner's DB or outbox as the worker's build directory. |

Output: one strict JSON object on stdout, no leading log lines or trailing records, exit 0 for a completed receipt. Example of a factual hold with no uncertain effect:

```json
{"schema":"venture-loop/result-v1","invocation_id":"<exact invocation id>","status":"hold","reason":"APP_WINDOW_RECORDER_UNAVAILABLE","output":{}}
```

For success use `status: "ok"`, `output: {...}`, no required `reason`. Exit nonzero if work errored or there is an ambiguous mutation, so the runner records the attempted invocation as uncertain. `hold` means no irreversible pending effect or the worker has externally reconciled it; it is terminal for that run. Known hold codes like `APP_WINDOW_RECORDER_UNAVAILABLE`, `HOST_ARCHITECTURE_UNSUPPORTED`, `SCREEN_RECORDING_NOT_PREAUTHORIZED`, `MUSIC_EVIDENCE_MISSING` and `HARNESS_UNAVAILABLE` pass through; arbitrary text becomes `WORKER_HOLD`. Store detailed diagnostics only in private worker records under the same invocation. No slow stdout streaming: stdout max 1 MiB, stderr dropped and capped at 64 KiB. Deadline clamps the configured whole-worker timeout, including pipe I/O. No fallback/automatic retry. STOP or timeout can end a local worker group, but cannot prove a remote request stopped: do not daemonize or assume killed means rolled back.

## Gated outputs

All digests are 64 lowercase SHA-256 hex characters. A file ref has **exact** keys `{ "path": "relative/file.ext", "sha256": "…", "bytes": 123 }`. Positive size, regular file under the declared attempt directory, no symlink/traversal and maximum 2 GiB. The runner hashes bytes landed by the trusted wrapper; it does not independently decode a movie, launch a Mac app inside a DMG, authenticate a provider, or verify a platform's URL. Workers must create those real receipts and retain the proof, not fabricate matching strings.

| Action | Output accepted by the orchestrator |
|---|---|
| `generate_shortlist` | `target_date`, ordered `candidates` (`slug`, `name`, `idea`, two `critics`). Each critic supplies a distinct `receipt`, `admitted: true`, `known_equivalent: false`, `native_mac_fit: true`, and integer `scores` (1–5): `novelty >=4`, `ambition >=4`, `buildability >=3`, `audience_specificity >=4`, `organic_reach >=3`, `mac_fit >=3`. Cap work at five batches and the supplied deadline. Do not promote unqualified results. |
| `approve` | `decision: BUILD/MODIFY/STOP`. BUILD also supplies exact `venture_slug` and `selected_idea`, `objective`, `permissions`, `success_criteria`. The runner locks these; changes require a new approved scope, not a repair. |
| `verify` | `accepted` boolean and `summary`. If true in configured mode: exact `installer` ref (`.dmg` for public delivery), `strict_signature: true`, `tests_receipt`, `signing_receipt`, `resources_receipt`, and one `runtime_targets` record per pinned target architecture (`arch`, `minimum_macos`, `launched: true`, distinct `receipt`). The shipped workflow pins macOS `15.0` for `arm64` and `x86_64`; the private Apple Silicon profile pins only `arm64`. When a minimum is pinned, every target's recorded deployment version must match it (`15.0.0` is equivalent to `15.0`). Measure it inside the exact artifact, not an earlier loose build. Deployment metadata and a launch on a newer OS do not prove runtime support on the minimum OS. Public delivery additionally requires `signing_kind: developer_id`, `notarization_receipt`, and each target's `runtime_kind: installed_gui` and exact `installer_sha256`. A headless or untyped sample receipt or private app ZIP cannot satisfy public delivery. If tests failed, `accepted: false` enables a fresh review/repair, never PASS. |
| `review` | One typed `verdict: PASS/REWORK/STOP`; `summary`, distinct `review_receipt`, exact `scope_id`, `verification_id`, and for PASS the exact `installer_sha256`. Read-only independent evidence, not a builder summary or a prose keyword. |
| `finalize` | `summary`, `changelog` with exact `## Day N of 7` line, optionally `promo_brief`; Day 7 also needs `review` and `lessons`. The runner seals the exact verified installer and these notes; the final writer cannot swap installer bytes. |
| `publish_release`, `publish_site` | `package_id`, `manifest_sha256`, verified HTTPS `url`, `readback_receipt`. Do not return an enqueue acknowledgment. Operate on exactly one package and independently read the resulting release/site. |
| `collect_feedback` | Exact `slug`, `totals` (unreported values `null`, measured counts integers), and `unavailable` array. A blocked feedback worker does not erase successful release/site checkpoints or gate tomorrow's Creation. |
| Other Creation tasks | Descriptive JSON (small enough to include as declared `prior`). Explicitly return evidence/unknowns; do not invent status. |

Every media result repeats `package_id`, `manifest_sha256`, and `job_id` from the request. Additionally:

| Action | Media evidence |
|---|---|
| `capture` | `installer_sha256` from the exact package context, `clip` ref (`.mov` or `.mp4`), `capture_date` equals job date, `muted: true`, `window_only: true`, `playback_rate: 1`, `motion_verified: true`, different `recording_receipt` and `motion_review_receipt`. Both prove the exact packaged app and real motion; a screenshot is not motion. No display-level or unsanctioned input workaround. |
| `music` | `audio` ref to the whole verified source, `whole_source_voice_free: true`, `public_use_cleared: true`, `credit`, HTTPS `license_url`, `source_review_receipt` and `beats_receipt`. No narration/vocals or unsupported rights claims. |
| `render` | `video` `.mp4` and `cover` image refs, `clip_sha256` and `audio_sha256`, `duration_s` 30–50, `voice_free: true`, `qa_receipt`, `format: build_log` Days 1–6 or `premiere` on Day 7 (`stills_used_as_hero_or_cover: false`). Independently check the encoded bytes, exact beat timing, privacy, audio and readable real action. |
| `preview` | `video_sha256`, `cover_sha256`, `copy_sha256`, `platform: youtube`, exact `channel`, `visibility: private/unlisted/public`, `preview_receipt`, `submitted: false`. The normal connector must show the actual matching assets/copy for approval. Retain a private connector reference with the attempt; the dashboard is not an uploader. |

## DeepSeek Harness mapping

Keep scheduling out of the model. Hand a fixed per-action request to an approved DeepSeek Harness scope via a reviewed wrapper. For example `build/front/backend/repair` can use a scoped write/build profile, `research/review` a fresh read-only inspection profile, and `approve/learn/finalize` a typed answer profile. The native `verify` wrapper should execute actual tests, inspect mounted artifact slices/resources/signature, and collect exact-target runtime receipts. Media has a dedicated reviewed Mac worker/profile and exact-package authority. Do not repurpose another scheduler's signed authority as a generic ingress. No production worker routes or credentials are installed by this bundle.
