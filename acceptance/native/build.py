#!/usr/bin/env python3
"""Build and verify one private, native Apple Silicon Field Cards demo."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import zipfile


SOURCE = Path(__file__).resolve().parent
sys.path[:0] = [str(SOURCE.parent), str(SOURCE.parent.parent)]  # Fixed local imports under Python -I.
from artifact_check import BUNDLE_ID, DEFAULT_MINIMUM_MACOS, CheckFailed, deployment_target
from venture_loop.config import normalize_macos_version

ARCH = "arm64"
EXECUTABLE = "FieldCards"
APP_NAME = f"{EXECUTABLE}.app"
DMG_NAME = f"{EXECUTABLE}.dmg"
DMG_FORMAT = "UDZO"
XCRUN = ("/usr/bin/xcrun", "--no-cache", "--sdk", "macosx")
CODESIGN = "/usr/bin/codesign"
HDIUTIL = "/usr/bin/hdiutil"


class BuildError(Exception):
    pass


def run(step, argv, env):
    args = [str(arg) for arg in argv]
    result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                            encoding="utf-8", errors="replace", check=False)
    if result.returncode != 0:
        diagnostic = "\n".join(text.strip() for text in (result.stderr, result.stdout) if text.strip())
        raise BuildError(f"{step} failed (exit {result.returncode}): {shlex.join(args)}\n{diagnostic}")
    return result


def prepare_out(requested):
    path = requested.expanduser()
    if path.is_symlink():
        raise BuildError(f"--out must not be a symlink: {path}")
    out = path.resolve()
    if out.exists():
        if not out.is_dir() or any(out.iterdir()):
            raise BuildError(f"--out must be a new or empty directory: {out}")
    else:
        if not out.parent.is_dir():
            raise BuildError(f"parent of --out must already exist: {out.parent}")
        out.mkdir(mode=0o700)
    return out


def sign_and_verify(path, identifier, env, *, bundle=False):
    run(f"sign {path.name}", [CODESIGN, "--force", "--sign", "-", "--timestamp=none",
                             "--identifier", identifier, path], env)
    verify = [CODESIGN, "--verify", "--strict", "--verbose=2"]
    if bundle:
        verify.append("--deep")
    run(f"strict signature verification for {path.name}", [*verify, path], env)
    display = run(f"inspect signer for {path.name}", [CODESIGN, "--display", "--verbose=4", path], env)
    lines = (display.stdout + display.stderr).splitlines()
    if "Signature=adhoc" not in lines or f"Identifier={identifier}" not in lines:
        raise BuildError(f"{path.name} does not have the expected ad-hoc identity {identifier}")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build(out, package_format, minimum_macos=DEFAULT_MINIMUM_MACOS):
    target = f"{ARCH}-apple-macosx{minimum_macos}"
    app = out / APP_NAME
    contents = app / "Contents"
    macos = contents / "MacOS"
    executable = macos / EXECUTABLE
    package = out / (DMG_NAME if package_format == "dmg" else f"{EXECUTABLE}.zip")
    with tempfile.TemporaryDirectory(prefix=".fieldcards-work-", dir=out) as tmp:
        work = Path(tmp)
        env = dict(os.environ, TMPDIR=f"{work}/", LC_ALL="C", COPYFILE_DISABLE="1")
        sdk = run("locate macOS SDK", [*XCRUN, "--show-sdk-path"], env).stdout.strip()
        macos.mkdir(parents=True)
        (contents / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleDisplayName": "Field Cards",
            "CFBundleExecutable": EXECUTABLE,
            "CFBundleIdentifier": BUNDLE_ID,
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleName": "Field Cards",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "1.0",
            "CFBundleVersion": "1",
            "LSMinimumSystemVersion": minimum_macos,
            "LSRequiresNativeExecution": True,
            "NSPrincipalClass": "NSApplication",
        }, sort_keys=True))
        run("compile AppKit executable", [
            *XCRUN, "swiftc", "-swift-version", "6", "-O", "-warnings-as-errors",
            "-sdk", sdk, "-target", target, "-module-name", EXECUTABLE,
            "-module-cache-path", work / "module-cache", "-framework", "AppKit",
            SOURCE / "Deck.swift", SOURCE / "App.swift", SOURCE / "main.swift", "-o", executable,
        ], env)
        arch = run("inspect Mach-O slices", [*XCRUN, "lipo", "-archs", executable], env).stdout.strip()
        if arch != ARCH:
            raise BuildError(f"expected exactly {ARCH}; got {arch!r}")
        sign_and_verify(app, BUNDLE_ID, env, bundle=True)
        load = run("inspect Mach-O deployment target", [*XCRUN, "vtool", "-show-build", executable], env).stdout
        observed = deployment_target(plistlib.loads((contents / "Info.plist").read_bytes()), load, minimum_macos)
        test = json.loads(run("run signed executable --self-test", [executable, "--self-test"], env).stdout)
        if not isinstance(test, dict) or test.get("ok") is not True or not test.get("checks"):
            raise BuildError("signed executable did not return a passing model self-test")

        if package_format == "zip":
            # Private code-signed app carrier only. Never simulates a DMG or requests image privileges.
            with zipfile.ZipFile(package, "x", compression=zipfile.ZIP_DEFLATED) as archive:
                for entry in (contents / "Info.plist", executable, contents / "_CodeSignature" / "CodeResources"):
                    if not entry.is_file() or entry.resolve() != entry:
                        raise BuildError("Expected a complete, real signed app before ZIP packaging")
                    archive.write(entry, entry.relative_to(out))
        else:
            payload = work / "payload"
            payload.mkdir()
            shutil.copytree(app, payload / APP_NAME)
            image = work / DMG_NAME
            run("create compressed private DMG", [HDIUTIL, "create", "-format", DMG_FORMAT,
                                                 "-fs", "HFS+", "-volname", "Field Cards",
                                                 "-srcfolder", payload, image], env)
            sign_and_verify(image, f"{BUNDLE_ID}.dmg", env)
            run("verify DMG checksum", [HDIUTIL, "verify", image], env)
            info = run("inspect DMG format", [HDIUTIL, "imageinfo", "-plist", image], env).stdout
            if plistlib.loads(info.encode("utf-8")).get("Format") != DMG_FORMAT:
                raise BuildError(f"imageinfo did not report the required {DMG_FORMAT} format")
            image.chmod(0o600)
            if package.resolve() != package or package.exists() or image.resolve() != image:
                raise BuildError(f"refusing to replace output: {package}")
            image.rename(package)

    return {
        "app": str(app), "package": str(package), "dmg": str(package) if package_format == "dmg" else None,
        "executable": str(executable), "package_format": package_format,
        "bundle_id": BUNDLE_ID, "arch": ARCH, "compiler_target": target, **observed,
        "signature": {"app": "ad-hoc strict", "dmg": "ad-hoc strict" if package_format == "dmg" else None},
        "dmg_format": DMG_FORMAT if package_format == "dmg" else None, "self_test": test,
        "sha256": {"executable": sha256(executable), "package": sha256(package)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", required=True, type=Path, help="explicit new or empty output directory")
    parser.add_argument("--package-format", choices=("dmg", "zip"), default="dmg",
                        help="zip is a private carrier for the signed app, not a disk image or notarized installer")
    parser.add_argument("--minimum-macos", default=DEFAULT_MINIMUM_MACOS,
                        help="exact app deployment target (default: %(default)s)")
    args = parser.parse_args()
    minimum_macos = normalize_macos_version(args.minimum_macos)
    if minimum_macos is None:
        parser.error("--minimum-macos must be a version like 15.0 or 15.0.1")
    try:
        if sys.platform != "darwin" or platform.machine() != ARCH:
            raise BuildError("run this helper with native arm64 Python on macOS")
        os.umask(0o077)
        receipt = build(prepare_out(args.out), args.package_format, minimum_macos)
    except (BuildError, CheckFailed, OSError, ValueError, plistlib.InvalidFileException) as error:
        print(f"Field Cards build: {error}", file=sys.stderr)
        return 1
    print(json.dumps(receipt, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
