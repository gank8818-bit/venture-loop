# Venture Loop · first boot on Apple Silicon

The Field Cards sample compiles natively for `arm64`, with a **macOS 15.0** deployment target and a **private ad hoc signature**, not Developer ID signing or notarization. This verifies the declared minimum; test on macOS 15 and on your actual target Mac before claiming runtime support there.

## Set up the new Mac

1. Clone the [source](https://github.com/gank8818-bit/venture-loop) into a fresh directory, or verify your source archive's checksum before extracting it. Use a native Terminal (no Rosetta), native Python 3.11+, and Xcode or Command Line Tools with Swift 6. The script checks prerequisites without installing or changing settings. FFmpeg/FFprobe are optional and not bundled.
2. Run this from the `venture-loop` directory:

   ```sh
   sh first-boot.sh doctor
   sh first-boot.sh rehearse --state "$HOME/venture-loop-first-test"
   # Optional: verifies encoding of a generated test pattern, not a recording.
   sh first-boot.sh encoder-probe
   ```

   `doctor` checks the actual chip, memory, tools and architecture. The bundled `rehearse` runs one current-date private acceptance day through the same engine and JSON command adapter: explicit test subject → native compile → sign and package ZIP → independently verify the exact packaged code → review PASS → private handoff → capture readiness. Its package uses `venture-private-release/1`, not the legacy publisher's contract. The default workers never call a model or Publishing connector, attach to an existing journal, or install a timer. Reusing that directory is refused.
3. **Interpret the exit code.** `0` means a verified private preview was reached; `3` means the native package passed but media did not; `2` means prerequisites or build/verification are held. The bundled capture worker intentionally reports `APP_WINDOW_RECORDER_UNAVAILABLE` at this stage. That is not a video success. See the run's `acceptance-result.json` and use the generated workflow to inspect the journal:

   ```sh
   python3 -B -m venture_loop --workflow "$HOME/venture-loop-first-test/rehearsal-workflow.toml" \
     --state "$HOME/venture-loop-first-test" status --json
   ```

The public repository ships no built samples, recordings, or run state. Each local build produces its own package hash. Keep generated journals and diagnostic receipts private: they can identify the host, paths, and exact run. Use a local build for testing and provision legitimate Developer ID signing and notarization for distribution. Do not disable Gatekeeper or copy signing keys or grants.

## Before allowing a real scheduled campaign

- Use a new state directory and an explicit action map: [worker protocol](docs/worker-protocol.md). The bundled local sample compiles Field Cards on demand; it is not a provisioned production DeepSeek Harness worker. Reuse your approved Harness with a dedicated fresh profile/scope, and prove actual build, tests and independent review. Verify the signed **production DMG**, rather than promoting the private sample ZIP or the headless test receipt.
- Provision the **approved window-only recorder** for the new Mac's logged-in session; use an ordinary one-time Screen Recording approval for the exact signed recorder, then prove that exact app/window's first frame, silent 1× action/result, original clip and teardown. Do not copy a grant from another Mac or use a display capture, older footage, or stills as a substitute. Once reviewed private `capture`, `music`, and `render` wrappers are actually available, use `sh first-boot.sh rehearse --state "$HOME/venture-loop-media-test" --media-commands /absolute/private/media.toml`. This only admits those three actions and writes a local preview; it cannot send the preview to an account. Validate the wrappers' permissions and output against the worker protocol first.
- Leave any existing deployment in charge until the new staged chain passes. If you switch, drain double triggers and enable exactly one scheduler. See [cutover and rollback](docs/deploy.md). No upload confirmation is supplied.
