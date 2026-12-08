# Field Cards · private native acceptance demo

Field Cards is a Swift/AppKit app for Apple Silicon. Its window title is **Field Cards — Venture Loop Test** and the bundle ID is `org.ventureloop.acceptance.fieldcards`. The [first-boot kit](../../FIRST-BOOT.md) runs it as the known private acceptance subject, not a production campaign app.

## Expected interaction

- A new session shows three observation cards: **Granite Ridge**, **Kelp Line**, and **Evening Meadow**. The search field gets initial focus; **⌘F** returns to it.
- Click **Add Sample** (or press **⌘N**) to prepend **Tide Pool Transect** and increase the count from 3 to 4. Type `tide pool` to see **1 of 4 cards**. Type `coast` to match the new card and **Kelp Line**. Clearing the query restores the full deck.
- Search matches all query terms across card titles, habitats, and notes, ignoring case and accents. An active search stays in place when a card is added. The next two samples are **Basalt Outcrop** and **Reed Bed Survey**; the add action then disables.

The deck and query live only in memory. The app has no network, login, camera, telemetry, automation, or screen/window capture functionality. All cards are fixed samples; there is no personal data store.

## Build and check without a GUI

From this directory, use macOS 15.0 or later, native arm64 Python 3.11+, and a selected Xcode with Swift 6 support. Give each build node its own new or empty directory under a private, existing parent. No third-party dependencies are required.

```sh
python3 build.py --out /absolute/private/path/build-node --package-format zip
/absolute/private/path/build-node/FieldCards.app/Contents/MacOS/FieldCards --self-test
```

- The shipped workflow passes macOS `15.0` to the worker, which compiles with `-target arm64-apple-macosx15.0`. This is also the standalone builder default. The builder and the two exact-archive checks require one `arm64` slice and matching `LSMinimumSystemVersion` and Mach-O `minos`. `15.0` and `15.0.0` are equivalent; neither an older nor a later deployment target matches the pin.
- The private rehearsal uses ZIP to carry the strictly verified ad hoc-signed app without image privileges. The standalone default (`--package-format dmg`) requires a session authorized to create disk images; it checks the app and DMG signatures, the UDZO image format, and the image checksum. Neither format is Developer ID signed or notarized by these helpers.
- On success, stdout is one compact JSON object with absolute paths, the compiler target and deployment readbacks, model check results, and SHA-256 hashes of the executable and package. Byte-identical archives across builds are not promised.
- `--self-test` exits before creating `NSApplication`. It calls the same deck model as the UI and emits one compact JSON object (`ok`, `checks`, `finalCount`, plus `failed` on a failed check). An unsuccessful build exits nonzero with diagnostics on stderr and no success JSON. If packaging fails after app verification, the signed app is left in the output directory; use a fresh directory for another full build.

## Verification boundary

A local Apple Silicon rehearsal verified the declared deployment target on a newer macOS release.

- The private rehearsal verified and independently reviewed the exact signed ZIP: `arm64` only, `LSMinimumSystemVersion` and `LC_BUILD_VERSION` both `15.0`, and strict signature and resource checks passed. The archived executable passed all **11** headless model checks in both processes.
- The native package was sealed privately. Rehearsal exited `3` at `APP_WINDOW_RECORDER_UNAVAILABLE`; no GUI launch, media capture, external release, or DMG retry was performed.
- The headless self-tests ran on macOS **26.5.1**, not macOS 15. The deployment metadata is not proof of runtime compatibility on macOS 15 or of M5 hardware acceptance.
