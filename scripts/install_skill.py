"""Copy Venture Loop instructions to an explicit, approved skills directory."""
from __future__ import annotations

import argparse
from pathlib import Path

NAME = "venture-loop"
SOURCE = Path(__file__).resolve().parents[1] / "skills" / NAME
# Copy only reviewed instruction files; write the discoverable entry point last.
FILES = ("references/quickstart.md", "references/portability-security.md", "SKILL.md")


def skill_files() -> dict[str, bytes]:
    files = {}
    for name in FILES:
        path = SOURCE / name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"Need a regular source file at {path}")
        with path.open("rb") as stream:
            data = stream.read(64 * 1024 + 1)
        if not 0 < len(data) <= 64 * 1024:
            raise ValueError(f"Invalid source size at {path}")
        data.decode("utf-8")
        files[name] = data
    return files


def destination(skills_dir: str) -> Path:
    if not skills_dir.strip():
        raise ValueError("Choose an existing, approved skills directory")
    path = Path(skills_dir).expanduser().absolute()
    parent = path.resolve(strict=True)
    if parent != path or not parent.is_dir():
        raise ValueError("Use the canonical path to an existing skills directory you control")
    target = parent / NAME
    try:
        target.lstat()
    except FileNotFoundError:
        return target
    raise FileExistsError(f"Refusing to overwrite existing entry: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skills-dir", required=True, help="existing approved parent directory, with no symlink components")
    parser.add_argument("--dry-run", action="store_true", help="check and show what would be copied without writing")
    args = parser.parse_args()

    created: Path | None = None
    try:
        target = destination(args.skills_dir)
        files = skill_files()
        if args.dry_run:
            print(f"Would install instructions only at {target}:")
            for name in files:
                print(f"  {name}")
            return
        target.mkdir()  # Exclusive even if another installer won the race.
        created = target
        (target / "references").mkdir()
        for name, data in files.items():
            with (target / name).open("xb") as stream:
                stream.write(data)
    except (OSError, RuntimeError, ValueError) as exc:
        if created is not None:
            parser.exit(1, f"Install incomplete at {created}; inspect that directory manually: {exc}\n")
        parser.exit(1, f"No skill installed: {exc}\n")
    print(f"Installed instructions only at {target / 'SKILL.md'}")


if __name__ == "__main__":
    main()
