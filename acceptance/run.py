"""First-boot readiness and a real, isolated, current-date Apple Silicon rehearsal."""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT), str(HERE)]

from artifact_check import DEFAULT_MINIMUM_MACOS
from venture_loop.adapter import AdapterFailure, CommandAdapter
from venture_loop.artifacts import read_package, sha_json
from venture_loop.config import ConfigError, Workflow, normalize_macos_version
from venture_loop.engine import Engine
from venture_loop.state import State, StateError, leader
from worker import MAPPED_ACTIONS


def tool(argv, timeout=12, *, env=None):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
        return p.stdout.strip() if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def rehearsal_workflow() -> Workflow:
    return Workflow.parse((ROOT / "workflow.toml").read_text(encoding="utf-8") + "\n" +
                          (HERE / "m5-profile.toml").read_text(encoding="utf-8"))


def doctor(state_path: Path | None = None, *, minimum_macos: str = DEFAULT_MINIMUM_MACOS) -> dict:
    darwin = platform.system() == "Darwin"
    mac = platform.mac_ver()[0] if darwin else None
    host_version = normalize_macos_version(mac)
    app_minimum = normalize_macos_version(minimum_macos)
    host_meets_minimum = (host_version is not None and app_minimum is not None and
                          tuple(map(int, host_version.split("."))) >= tuple(map(int, app_minimum.split("."))))
    arch = platform.machine()
    arm = darwin and arch == "arm64"
    # Same system Xcode selection as the reduced environment used by the command adapter.
    env = {"HOME": str(ROOT), "TMPDIR": str(ROOT), "PATH": os.defpath, "LC_ALL": "C"}
    swift = tool(["/usr/bin/xcrun", "--sdk", "macosx", "swiftc", "--version"], env=env) if arm else None
    sdk = tool(["/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path"], env=env) if swift else None
    swift_major = re.search(r"\bSwift version (\d+)", swift or "")
    toolchain = bool(swift_major and int(swift_major[1]) >= 6 and sdk and Path(sdk).is_dir())
    chip = tool(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"]) if darwin else None
    ram = tool(["/usr/sbin/sysctl", "-n", "hw.memsize"]) if darwin else None
    volume = state_path.resolve() if state_path is not None else ROOT
    while not volume.is_dir() and volume.parent != volume:
        volume = volume.parent
    storage = shutil.disk_usage(volume).free
    memory = int(ram) if ram and ram.isdecimal() else None
    m5 = bool(chip and re.search(r"\bM5 Pro\b", chip))
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    return {"schema": "venture-loop/apple-silicon-doctor-v1", "macos": mac, "architecture": arch,
            "chip": chip, "memory_bytes": memory, "m5_pro_hardware_here": m5,
             "app_minimum_macos": app_minimum, "host_meets_app_minimum": host_meets_minimum,
            "target_64_gib_here": memory == 64 * (1024**3), "python": platform.python_version(),
            "swift6_and_macos_sdk_available": toolchain, "free_bytes": storage,
            "app_rehearsal_ready": arm and host_meets_minimum and toolchain and sys.version_info >= (3, 11) and storage >= 1024**3,
            "media_tools_available": bool(ffmpeg and ffprobe),
            "approved_recorder_mapped_by_this_kit": False, "publishing_enabled": False,
            "note": "A new Mac must provision its own scoped Harness/native recorder credentials and permissions."}


def make_command_map() -> str:
    python = str(Path(sys.executable).resolve())
    rows = ["schema = 1"]
    for action in sorted(MAPPED_ACTIONS):
        rows += [f"\n[actions.{action}]", "argv = " + json.dumps([python, "-I", "-B", str(HERE / "worker.py"), action], ensure_ascii=False),
                 f"timeout_s = {300 if action == 'build' else 240 if action in ('verify', 'review') else 20}"]
    return "\n".join(rows) + "\n"


def save_json(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


MEDIA_ACTIONS = frozenset({"capture", "music", "render"})


class RehearsalAdapter:
    """Optional explicitly supplied private media workers; never a fallback route."""
    def __init__(self, native: CommandAdapter, media: CommandAdapter | None):
        if media is not None and not media.actions <= MEDIA_ACTIONS:
            raise StateError("A private media map may only bind capture, music and render; never release, site or preview")
        self.native, self.media = native, media
        self.digest = sha_json({"native": native.digest, "media": media.digest if media else None}) if media else native.digest

    def execute(self, action: str, request: dict, directory: Path, stop: Path) -> dict:
        if self.media is not None and action in MEDIA_ACTIONS:
            return self.media.execute(action, request, directory, stop)
        return self.native.execute(action, request, directory, stop)


def rehearse(path: Path, media_map: Path | None = None) -> tuple[dict, int]:
    workflow = rehearsal_workflow()
    ready = doctor(path, minimum_macos=workflow.minimum_macos or DEFAULT_MINIMUM_MACOS)
    if not ready["app_rehearsal_ready"]:
        return {"state": "held", "reason": "APPLE_SILICON_BUILD_PREREQUISITES_MISSING", "doctor": ready}, 2
    if path.exists() or path.is_symlink():
        raise StateError("Use a new private --state directory. A rehearsal does not replay prior effects.")
    root = path.resolve()
    if workflow.delivery != "private" or workflow.architectures != ("arm64",) or workflow.rehearsal_subject is None:
        raise StateError("A private-only arm64 target and explicit test app are required")
    media = CommandAdapter.from_file(media_map.resolve(strict=True)) if media_map is not None else None
    if media is not None and not media.actions <= MEDIA_ACTIONS:
        raise StateError("A private media map may only bind capture, music and render; never release, site or preview")
    now = datetime.now(workflow.zone)
    build = {"status": "not_started"}
    with leader(root), State(root, writable=True) as state:
        command_file = root / "rehearsal-commands.toml"
        with command_file.open("x", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(make_command_map())
        with (root / "rehearsal-workflow.toml").open("x", encoding="utf-8") as stream:
            stream.write(workflow.source)
        adapter = RehearsalAdapter(CommandAdapter.from_file(command_file), media)
        campaign = state.start_campaign(now.date().isoformat(), "configured", workflow, adapter.digest, now.isoformat())
        engine = Engine(state, campaign, workflow, adapter)
        try:
            runs = engine.rehearse_first_day()
        except KeyboardInterrupt:
            stopped_at = engine.now().isoformat()
            state.recover_interrupted(campaign, stopped_at)
            state.close_campaign(campaign["id"], stopped_at)
            save_json(root / "acceptance-interrupted.json", {"interrupted_at": stopped_at, "replay_allowed": False,
                      "campaign_id": campaign["id"], "instruction": "Reconcile the exact uncertain worker before any new attempt"})
            raise
        creation = next((r for r in runs if r["lane"] == "creation"), None)
        video = next((r for r in runs if r["lane"] == "video"), None)
        if creation and creation["status"] == "succeeded":
            package = engine.output(creation, "seal_package")
            manifest = read_package(engine.outbox, package, run=creation, campaign=engine._package_campaign(), mode="configured")
            if manifest["private_rehearsal"] is not True or any(manifest["steps"].values()):
                raise StateError("Private manifest has unexpectedly enabled external steps")
            entry = next(ref for ref in manifest["files"] if ref["role"] == "installer")
            expected = engine.required(creation, "verify")
            verify_node = workflow.action("creation", "verify")["id"]
            verifier = state.attempt_dir(creation["id"], verify_node, expected["attempt"]) / "native-probe.json"
            review_attempt = engine.required(creation, "review")
            review_node = workflow.action("creation", "review")["id"]
            reviewer = state.attempt_dir(creation["id"], review_node, review_attempt["attempt"]) / "independent-native-review.json"
            build_node = workflow.action("creation", "build")["id"]
            builder = state.attempt_dir(creation["id"], build_node, engine.required(creation, "build")["attempt"]) / "native-build.json"
            build = {"status": "verified_private_package", "package": package, "installer": entry,
                     "runtime_targets": expected["output"]["runtime_targets"], "build_receipt_file": str(builder),
                     "installer_file": str(engine.outbox / package["id"] / entry["path"]),
                     "manifest_file": str(engine.outbox / package["id"] / "release.json"),
                     "verification_receipt_file": str(verifier), "review_receipt_file": str(reviewer)}
        summary = {"schema": "venture-loop/apple-silicon-acceptance-v1", "date": now.date().isoformat(),
                   "host": ready, "workflow_sha256": workflow.digest, "command_mapping_sha256": adapter.digest,
                   "seed": "preselected private test app; not live idea generation",
                   "sample_creation_harness_model_calls": 0, "distribution": "private", "external_publishing": False,
                   "private_media_actions": sorted(media.actions) if media else [],
                   "state_directory": str(root), "campaign_id": campaign["id"], "build": build,
                   "runs": [{k: run[k] for k in ("id", "lane", "status", "current_node", "reason", "started_at", "ended_at")} for run in runs],
                   "end_to_end_pass": bool(video and video["status"] == "awaiting_review" and build["status"] == "verified_private_package")}
        state.close_campaign(campaign["id"], engine.now().isoformat())
        save_json(root / "acceptance-result.json", summary)
    return summary, (0 if summary["end_to_end_pass"] else 3 if build["status"] == "verified_private_package" else 2)


def encoder_probe() -> dict:
    """Technical decode/encode only. Input is generated, never a screen or app."""
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        return {"ok": False, "reason": "FFMPEG_NOT_AVAILABLE", "capture": False}
    with tempfile.TemporaryDirectory(prefix="venture-arm64-encoder-") as directory:
        file = str(Path(directory) / "technical-pattern.mp4")
        argv = [ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30",
                "-frames:v", "60", "-an", "-c:v", "h264_videotoolbox", "-realtime", "false", "-allow_sw", "0", file]
        try:
            before = datetime.now()
            encoded = subprocess.run(argv, capture_output=True, timeout=70)
            seconds = round((datetime.now() - before).total_seconds(), 3)
            decoded = tool([ffprobe, "-v", "error", "-count_frames", "-show_entries", "stream=codec_type,codec_name,width,height,nb_read_frames",
                            "-of", "json", file], 25) if not encoded.returncode else None
            stream = json.loads(decoded)["streams"] if decoded is not None else []
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
            stream = []
            seconds = None
        ok = (len(stream) == 1 and stream[0] == {"codec_name": "h264", "codec_type": "video", "width": 1920,
                                                "height": 1080, "nb_read_frames": "60"})
        return {"schema": "venture-loop/encoder-canary-v1", "ok": ok, "source": "generated hardware test pattern only",
                "architecture": platform.machine(), "encoder": "h264_videotoolbox, software fallback disabled",
                "stream": stream, "encode_wall_seconds": seconds, "capture": False, "campaign_render": False}


def interrupt(_signal, _frame):
    raise KeyboardInterrupt


def main() -> int:
    signal.signal(signal.SIGTERM, interrupt)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check native runtime and first-boot prerequisites, no effects")
    build = sub.add_parser("rehearse", help="run the native app and protected media gates once in private")
    build.add_argument("--state", type=Path, required=True, help="fresh, unwatched private state directory")
    build.add_argument("--media-commands", type=Path, help="optional operator-reviewed map, only capture/music/render; real private effects")
    sub.add_parser("encoder-probe", help="optional generated-pattern encoding test, not screen recording")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == "doctor":
            workflow = rehearsal_workflow()
            data = doctor(minimum_macos=workflow.minimum_macos or DEFAULT_MINIMUM_MACOS)
            rc = 0 if data["app_rehearsal_ready"] else 2
        elif args.command == "encoder-probe":
            data = encoder_probe()
            rc = 0 if data["ok"] else 2
        else:
            data, rc = rehearse(args.state, args.media_commands)
    except (AdapterFailure, ConfigError, OSError, StateError) as exc:
        print(f"Venture Loop acceptance held: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Venture Loop acceptance interrupted; do not replay this state directory.", file=sys.stderr)
        return 130
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
