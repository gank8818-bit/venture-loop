"""Export a code-only bundle without private operator notes, binaries, or state."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    ".gitignore", "AGENTS.md", "README.md", "workflow.toml", "commands.example.toml", "adapters/hold_worker.py",
    "docs/deploy.md", "docs/worker-protocol.md", "scripts/export_bundle.py", "scripts/install_skill.py",
    "skills/venture-loop/SKILL.md", "skills/venture-loop/references/quickstart.md",
    "skills/venture-loop/references/portability-security.md",
    "tests/test_adapter.py", "tests/test_artifacts.py", "tests/test_dashboard.py", "tests/test_runner.py",
    "venture_loop/__init__.py", "venture_loop/__main__.py", "venture_loop/adapter.py", "venture_loop/artifacts.py",
    "venture_loop/config.py", "venture_loop/dashboard.py", "venture_loop/engine.py", "venture_loop/evidence.py",
    "venture_loop/fixture.py", "venture_loop/report.py", "venture_loop/state.py", "venture_loop/web/index.html",
    "venture_loop/web/dashboard.css", "venture_loop/web/dashboard.js", "venture_loop/web/ux-brief.json",
    "FIRST-BOOT.md", "first-boot.sh", "acceptance/m5-profile.toml", "acceptance/run.py", "acceptance/worker.py",
    "acceptance/artifact_check.py", "acceptance/native/App.swift", "acceptance/native/Deck.swift", "acceptance/native/main.swift",
    "acceptance/native/build.py", "acceptance/native/README.md", "tests/test_arm64_policy.py",
    "venture_loop/loops.py", "tests/test_loops.py", "tests/test_cli_skill.py",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new .tar.gz destination (will not overwrite)")
    args = parser.parse_args()
    out = args.output.absolute()
    if not out.name.endswith(".tar.gz"):
        parser.error("output must end in .tar.gz")
    inputs = {}
    for name in FILES:
        path = ROOT / name
        if path.resolve() != path or not path.is_file():
            parser.error(f"bundle needs the regular source file {name}")
        with path.open("rb") as f:
            data = f.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            parser.error(f"unexpected oversized source file {name}")
        inputs[name] = data
    archive = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=archive, mtime=0) as payload, \
            tarfile.open(fileobj=payload, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, contents in sorted(inputs.items()):
            member = tarfile.TarInfo(f"venture-loop/{name}")
            member.size, member.mode = len(contents), 0o644
            tar.addfile(member, io.BytesIO(contents))
    data = archive.getvalue()
    with out.open("xb") as stream:
        stream.write(data)
    print(f"{hashlib.sha256(data).hexdigest()}  {out.name}  ({len(inputs)} code/docs/test files)")


if __name__ == "__main__":
    main()
