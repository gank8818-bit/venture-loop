"""Independent, non-GUI proof of the exact private Field Cards app archive."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import plistlib
import re
import stat
import subprocess
import zipfile
from contextlib import contextmanager
from pathlib import Path

from venture_loop.config import normalize_macos_version

DEFAULT_MINIMUM_MACOS = "15.0"
BUNDLE_ID = "org.ventureloop.acceptance.fieldcards"
APP = "FieldCards.app"
EXPECTED = {f"{APP}/Contents/Info.plist", f"{APP}/Contents/MacOS/FieldCards", f"{APP}/Contents/_CodeSignature/CodeResources"}


class CheckFailed(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise CheckFailed(message)


def call(argv, timeout=30):
    try:
        return subprocess.run([str(arg) for arg in argv], env={**os.environ, "LC_ALL": "C"},
                              capture_output=True, text=True, check=True, timeout=timeout)
    except subprocess.CalledProcessError as exc:
        raise CheckFailed(f"{Path(str(argv[0])).name} exited {exc.returncode}") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckFailed(f"{Path(str(argv[0])).name}: {type(exc).__name__}") from None


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def deployment_target(info: dict, build: str, minimum_macos: str | None) -> dict:
    platforms = re.findall(r"(?m)^[ \t]*platform[ \t]+(\S+)[ \t]*$", build)
    minima = re.findall(r"(?m)^[ \t]*minos[ \t]+(\S+)[ \t]*$", build)
    require(platforms == ["MACOS"] and len(minima) == 1, "Expected one Mach-O macOS deployment target")
    plist_minimum = info.get("LSMinimumSystemVersion")
    mach_minimum = normalize_macos_version(minima[0])
    require(mach_minimum is not None and normalize_macos_version(plist_minimum) == mach_minimum,
            "Signed app metadata and Mach-O disagree on minimum macOS")
    if minimum_macos is not None:
        require(mach_minimum == normalize_macos_version(minimum_macos),
                f"Expected exact macOS {minimum_macos} deployment target; found {mach_minimum}")
    return {"minimum_macos": mach_minimum, "plist_minimum_macos": plist_minimum, "mach_o_minimum_macos": minima[0]}


@contextmanager
def unpack(package: Path, directory: Path):
    if package.suffix == ".zip":
        copied = directory / "verified-app"
        copied.mkdir(mode=0o700)
        with zipfile.ZipFile(package) as archive:
            rows = archive.infolist()
            require(len(rows) == len(EXPECTED) and {item.filename for item in rows} == EXPECTED,
                    "Unexpected or duplicate Field Cards archive paths")
            for item in rows:
                info = item.external_attr >> 16
                require(not item.is_dir() and stat.S_ISREG(info) and 0 < item.file_size <= 24 * 1024**2,
                        "Unsafe Field Cards archive member")
                target = copied / item.filename
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(archive.read(item))
                target.chmod(0o700 if item.filename.endswith("/MacOS/FieldCards") else 0o600)
        yield copied / APP
        return
    mount = directory / "verified-image"
    mount.mkdir(mode=0o700)
    # This mounts only the known image for file verification; never opens a GUI app or Finder.
    call(["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen", "-mountpoint", mount, package], 60)
    try:
        require(os.path.ismount(mount), "Expected the owned read-only DMG mount")
        yield mount / APP
    finally:
        require(os.path.ismount(mount), "The owned image mount disappeared; reconcile it")
        call(["/usr/bin/hdiutil", "detach", mount], 35)
        require(not os.path.ismount(mount), "Owned DMG mount did not retire")


def artifact_probe(package: Path, directory: Path, *, invocation: str, minimum_macos: str | None = None) -> dict:
    require(platform.system() == "Darwin" and platform.machine() == "arm64", "Need a native Apple Silicon Mac")
    require(package.is_file() and package.resolve() == package and package.suffix in (".dmg", ".zip"),
            "Need the exact regular private app archive")
    require(directory.is_dir() and directory.resolve() == directory, "Need an exact private evidence directory")
    before = digest(package)
    with unpack(package, directory) as app:
        require(app.is_dir() and not app.is_symlink(), "Exact packaged app not found")
        info_path = app / "Contents" / "Info.plist"
        require(info_path.is_file() and info_path.resolve() == info_path, "Missing signed app metadata")
        info = plistlib.loads(info_path.read_bytes())
        require(info.get("CFBundleIdentifier") == BUNDLE_ID and info.get("CFBundleExecutable") == "FieldCards",
                "Wrong app bundle or executable identity")
        binary = app / "Contents" / "MacOS" / "FieldCards"
        require(binary.is_file() and binary.resolve() == binary and os.access(binary, os.X_OK), "Wrong executable path")
        call(["/usr/bin/codesign", "--verify", "--deep", "--strict", app])
        signing = call(["/usr/bin/codesign", "-dv", "--verbose=4", app]).stderr.splitlines()
        require(f"Identifier={BUNDLE_ID}" in signing and "Signature=adhoc" in signing,
                "Expected private ad hoc signature and exact identifier")
        arches = call(["/usr/bin/xcrun", "lipo", "-archs", binary]).stdout.split()
        require(arches == ["arm64"], "Expected exact native arm64 architecture")
        build = call(["/usr/bin/xcrun", "vtool", "-show-build", binary]).stdout
        target = deployment_target(info, build, minimum_macos)
        binary_sha = digest(binary)
        tests = json.loads(call([binary, "--self-test"], 20).stdout)
        require(isinstance(tests, dict) and tests.get("ok") is True and tests.get("checks"), "Native app tests did not pass")
        signed_resources = app / "Contents" / "_CodeSignature" / "CodeResources"
        require(signed_resources.is_file() and signed_resources.resolve() == signed_resources, "Missing resource seal")
        result = {"schema": "venture-loop/macos-artifact-probe-v1", "invocation_id": invocation,
                  "bundle_id": BUNDLE_ID, "architecture": arches[0], **target,
                  "host_chip": call(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"]).stdout.strip(),
                  "host_macos": platform.mac_ver()[0], "strict_signature": True, "signing": "adhoc_private",
                  "artifact_format": package.suffix.removeprefix("."), "installer_sha256": before, "executable_sha256": binary_sha,
                  "resources": {"Info.plist": digest(info_path), "CodeResources": digest(signed_resources)},
                  "runtime_kind": "headless_self_test", "runtime_checks": tests, "gui_launched": False}
    require(digest(package) == before, "App archive changed during testing")
    return result
