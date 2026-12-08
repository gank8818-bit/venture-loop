"""Immutable, local handoff from a reviewed installer to Publishing.

Roots are selected by the caller and must be stable. In particular, a fixture
outbox must be private and unwatched: even a record-only package can enter the
installed publisher's catalog if put in a watched directory. A package pin is
an integrity check, not authorization to publish. Binary and installed-app
checks belong to the verification worker, not this module.
"""
from __future__ import annotations

import ctypes
import errno
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import sys
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path


_CONTRACT = "venture-release/1"
_PROJECT = "venture-loop"
_STEPS = ("release", "site", "videos", "social", "feedback")
_EXTENSIONS = {"configured": (".dmg",), "fixture": (".txt",)}
_ROLES = {
    "files": {"installer", "source", "screenshot", "capture"},
    "notes": {"changelog", "readme", "promo-brief", "review", "outcome"},
}
_REF_KEYS = {"path", "bytes", "sha256"}
_HEX = re.compile(r"[0-9a-f]{64}")
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")  # Installed catalog's SLUG_RE.
_ID = re.compile(r"[a-z0-9][a-z0-9.-]{2,99}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
_MAX_BYTES = 2 * 1024**3
_MAX_MANIFEST_BYTES = 1024**2
_BLOCK = 1024**2
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class EvidenceError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _need(ok, code: str, message: str) -> None:
    if not ok:
        raise EvidenceError(code, message)


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def sha_json(obj) -> str:
    """SHA-256 of sorted, compact UTF-8 JSON with no trailing newline."""
    return hashlib.sha256(_json_bytes(obj)).hexdigest()


def _digest(value) -> bool:
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def _object(value, code: str, label: str) -> dict:
    _need(isinstance(value, dict), code, f"{label} must be an object")
    return value


def _text(value, code: str, label: str) -> str:
    _need(isinstance(value, str) and value.strip(), code, f"{label} must be nonblank text")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise EvidenceError(code, f"{label} must be valid UTF-8 text") from exc
    return value


def _parts(value) -> tuple[str, ...]:
    _need(isinstance(value, str) and "\\" not in value
          and not re.match(r"^[a-zA-Z]:", value)
          and all(ord(c) >= 32 and ord(c) != 127 for c in value),
          "ARTIFACT_PATH", "Expected a portable relative artifact path")
    parts = tuple(value.split("/"))
    _need(all(part not in ("", ".", "..") for part in parts),
          "ARTIFACT_PATH", "Artifact paths cannot be absolute or contain empty, . or .. components")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise EvidenceError("ARTIFACT_PATH", "Artifact paths must be UTF-8") from exc
    return parts


def _ref_parts(ref: dict, extensions: tuple[str, ...] | None = None) -> tuple[str, ...]:
    _need(isinstance(ref, dict) and ref.keys() == _REF_KEYS and _digest(ref.get("sha256")),
          "ARTIFACT_REF", "Expected exactly path, bytes and a lowercase SHA-256")
    _need(type(ref["bytes"]) is int and 0 < ref["bytes"] <= _MAX_BYTES,
          "ARTIFACT_SIZE", "Artifact size must be an integer between 1 byte and 2 GiB")
    parts = _parts(ref["path"])
    _need(extensions is None or Path(parts[-1]).suffix in extensions,
          "ARTIFACT_EXTENSION", f"Unexpected extension for {ref['path']!r}")
    return parts


@contextmanager
def _checked_io():
    try:
        yield
    except OSError as exc:
        code = "ARTIFACT_PATH" if exc.errno in (errno.ELOOP, errno.ENOTDIR) else "ARTIFACT_IO"
        raise EvidenceError(code, f"Artifact filesystem operation failed: {exc}") from exc


@contextmanager
def _directory(name: Path | str, parent: int | None = None, *, trusted_alias: bool = False):
    flags = _DIR_FLAGS & ~os.O_NOFOLLOW if trusted_alias else _DIR_FLAGS
    fd = os.open(name, flags, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _walk(root: int, parts: tuple[str, ...]):
    fd = os.dup(root)
    try:
        for part in parts:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _stamp(st: os.stat_result) -> tuple:
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_ctime_ns, st.st_mtime_ns)


def _check_link(parent: int, name: str, fd: int) -> None:
    opened = os.fstat(fd)
    linked = os.stat(name, dir_fd=parent, follow_symlinks=False)
    _need(os.path.samestat(opened, linked), "ARTIFACT_CHANGED", f"Path changed: {name!r}")


def _measure(root: int, parts: tuple[str, ...], *, size: int | None = None,
             limit: int = _MAX_BYTES, sink=None) -> tuple[int, str]:
    """Read a bounded regular file through descriptors; never follow a child link."""
    label = "/".join(parts)
    name = parts[-1]
    digest = hashlib.sha256()
    with _walk(root, parts[:-1]) as parent:
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        _need(stat.S_ISREG(before.st_mode), "ARTIFACT_PATH", f"Not a regular file: {label!r}")
        _need(0 < before.st_size <= limit and (size is None or before.st_size == size),
              "ARTIFACT_SIZE", f"Wrong or out-of-range byte count: {label!r}")
        fd = os.open(name, _FILE_FLAGS, dir_fd=parent)
        try:
            expected = _stamp(before)
            _need(_stamp(os.fstat(fd)) == expected, "ARTIFACT_CHANGED", f"File changed: {label!r}")
            count = 0
            while chunk := os.read(fd, min(_BLOCK, before.st_size - count + 1)):
                count += len(chunk)
                _need(count <= before.st_size, "ARTIFACT_SIZE", f"File grew: {label!r}")
                digest.update(chunk)
                if sink is not None:
                    sink.write(chunk)
            _need(count == before.st_size, "ARTIFACT_SIZE", f"File shrank: {label!r}")
            _need(_stamp(os.fstat(fd)) == expected, "ARTIFACT_CHANGED", f"File changed: {label!r}")
            # Detect a replaced leaf or parent path during the read, not just a changed open inode.
            with _walk(root, parts[:-1]) as current:
                linked = os.stat(name, dir_fd=current, follow_symlinks=False)
                _need(_stamp(linked) == expected, "ARTIFACT_CHANGED", f"Path changed: {label!r}")
        finally:
            os.close(fd)
    return count, digest.hexdigest()


def _verify_ref(root: int, parts: tuple[str, ...], ref: dict, *, sink=None) -> None:
    _, digest = _measure(root, parts, size=ref["bytes"], sink=sink)
    _need(digest == ref["sha256"], "ARTIFACT_HASH", f"SHA-256 mismatch: {ref['path']!r}")


def file_ref(root: Path, ref: dict, *, extensions: tuple[str, ...] | None = None) -> Path:
    """Validate a reference under a trusted root; the result is not an open handle."""
    parts = _ref_parts(ref, extensions)
    with _checked_io(), _directory(root, trusted_alias=True) as fd:
        _verify_ref(fd, parts, ref)
    return root.joinpath(*parts)


def make_ref(root: Path, path: Path) -> dict:
    """Hash a concrete Path lexically under root (relative Paths are cwd-relative)."""
    try:
        relative = path.absolute().relative_to(root.absolute()).as_posix()
    except ValueError as exc:
        raise EvidenceError("ARTIFACT_PATH", "Artifact path is not under its root") from exc
    parts = _parts(relative)  # Do not resolve away .. or symlinks below the root.
    with _checked_io(), _directory(root, trusted_alias=True) as fd:
        count, digest = _measure(fd, parts)
    return {"path": relative, "sha256": digest, "bytes": count}


def _calendar(value, label: str) -> date:
    _need(isinstance(value, str) and _DATE.fullmatch(value), "CAMPAIGN_DATE", f"Invalid {label}")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise EvidenceError("CAMPAIGN_DATE", f"Invalid {label}") from exc


def _timestamp(value) -> str:
    _need(isinstance(value, str) and _TIMESTAMP.fullmatch(value),
          "MANIFEST_DATE", "created_at requires an ISO-8601 timestamp with offset or Z")
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:
        raise EvidenceError("MANIFEST_DATE", "Invalid created_at timestamp") from exc
    return value


def _expected(run: dict, campaign: dict, mode: str) -> dict:
    """Fields the journal can independently match at any later stage."""
    _object(run, "RUN_INVALID", "run")
    _object(campaign, "CAMPAIGN_INVALID", "campaign")
    _need(mode in ("configured", "fixture") and campaign.get("mode") == mode
          and run.get("mode", mode) == mode, "MODE_MISMATCH", "Run and campaign must use the requested mode")
    run_id = _text(run.get("id"), "RUN_INVALID", "run.id")
    campaign_id = _text(campaign.get("id"), "CAMPAIGN_INVALID", "campaign.id")
    _need(run.get("campaign_id", campaign_id) == campaign_id,
          "CAMPAIGN_MISMATCH", "Run belongs to a different campaign")
    slug = campaign.get("slug")
    _need(isinstance(slug, str) and _SLUG.fullmatch(slug), "CAMPAIGN_INVALID", "Invalid product slug")
    day, days = run.get("day"), campaign.get("days")
    run_date, start = _calendar(run.get("date"), "run.date"), _calendar(campaign.get("start"), "campaign.start")
    _need(type(days) is int and days == 7 and type(day) is int and 1 <= day <= days
          and (run_date - start).days == day - 1, "CAMPAIGN_DAY", "Run date and day must match the seven-day campaign")
    final = day == days
    rebuild = run.get("rebuild", False)
    _need(run.get("final", final) is final and campaign.get("final", final) is final and type(rebuild) is bool,
          "CAMPAIGN_DAY", "Invalid final day or rebuild flag")
    package_id = f"{run_date.isoformat()}-{slug}-{run_id[:12]}"
    _need(_ID.fullmatch(package_id), "PACKAGE_ID", "Run prefix cannot form a valid package ID")
    name = _text(campaign.get("name"), "CAMPAIGN_INVALID", "campaign.name")
    _need(len(name.encode("utf-16-le")) <= 160, "CAMPAIGN_INVALID", "Product name exceeds 80 UTF-16 code units")
    fixture = mode == "fixture"
    delivery = campaign.get("delivery", "public")
    _need(delivery in ("public", "private"), "MODE_MISMATCH", "Invalid package delivery policy")
    private = not fixture and delivery == "private"
    return {
        "contract": "venture-private-release/1" if private else _CONTRACT,
        "id": package_id,
        "producer": {"project": _PROJECT, "run": run_id, "run_date": run_date.isoformat()},
        "product": {"slug": slug, "name": name, "kind": "mac-app"},
        "campaign": {"id": campaign_id, "start": start.isoformat(), "day": day, "days": days,
                     "final": final, "theme": _text(run.get("theme"), "RUN_INVALID", "run.theme"),
                     "thesis": _text(campaign.get("thesis"), "CAMPAIGN_INVALID", "campaign.thesis"),
                     "rebuild": rebuild},
        "fixture": fixture,
        **({"private_rehearsal": True} if private else {}),
        "steps": {step: not fixture and not private and step != "social" for step in _STEPS},
    }


def _review(manifest_review: dict) -> None:
    code = "REVIEW_INVALID"
    _object(manifest_review, code, "review")
    _need(manifest_review.get("verdict") == "PASS", code, "A package requires a PASS review")
    for key in ("scope_id", "verification_id", "summary"):
        _text(manifest_review.get(key), code, f"review.{key}")
    _need(_digest(manifest_review.get("installer_sha256")), code, "Review must bind a lowercase installer SHA-256")
    if "review_receipt" in manifest_review:
        receipt = manifest_review["review_receipt"]
        _need(_digest(receipt) and receipt != manifest_review["verification_id"], code,
              "Review receipt must be independent of the verification invocation")


def _bound_review(scope: dict, verification: dict, review: dict, expected: dict, installer: dict) -> dict:
    code = "REVIEW_BINDING"
    _object(scope, code, "scope")
    _review(review)
    scope_id = _text(scope.get("id"), code, "scope.id")
    verification_id = _text(verification.get("invocation_id"), code, "verification.invocation_id")
    _need(verification.get("accepted", True) is True, code, "Verification did not accept the installer")
    _need(scope_id == review["scope_id"] and verification_id == review["verification_id"]
          and installer["sha256"] == review["installer_sha256"], code,
          "PASS must bind the current scope, verification invocation and installer SHA-256")
    producer, product = expected["producer"], expected["product"]
    _need(scope.get("run_id", producer["run"]) == producer["run"]
          and scope.get("date", producer["run_date"]) == producer["run_date"]
          and scope.get("slug", product["slug"]) == product["slug"], code,
          "Scope belongs to a different run, date or product")
    return {key: review[key] for key in ("verdict", "scope_id", "verification_id", "installer_sha256",
                                        "summary", "review_receipt") if key in review}


def _notes(final: dict, day7: bool) -> dict[str, tuple[str, bytes]]:
    keys = [("changelog", "CHANGELOG.md", "changelog")]
    if day7:
        keys.extend((("review", "REVIEW.md", "review"), ("lessons", "LESSONS.md", "outcome")))
    if "promo_brief" in final:
        keys.append(("promo_brief", "promo-brief.md", "promo-brief"))
    return {name: (role, _text(final.get(key), "OUTCOME_INVALID", f"final.{key}").encode("utf-8"))
            for key, name, role in keys}


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON member")
    return result


def _not_json(value):
    raise ValueError(f"non-JSON constant: {value}")


def _read_manifest(root: int, expected: dict, manifest_sha: str, extensions: tuple[str, ...]) -> dict:
    buf = io.BytesIO()
    _, digest = _measure(root, ("release.json",), limit=_MAX_MANIFEST_BYTES, sink=buf)
    _need(digest == manifest_sha, "MANIFEST_HASH", "release.json does not match the package pin")
    try:
        release = json.loads(buf.getvalue().decode("utf-8"), object_pairs_hook=_unique_object,
                             parse_constant=_not_json)
    except (ValueError, RecursionError) as exc:
        raise EvidenceError("MANIFEST_INVALID", "release.json is not unambiguous UTF-8 JSON") from exc
    code = "MANIFEST_INVALID"
    _object(release, code, "release.json")
    _need(release.keys() == expected.keys() | {"created_at", "review", "files", "notes"}, code,
          "Unexpected or missing manifest fields")
    _timestamp(release["created_at"])
    _need(all(release[key] == expected[key] for key in ("contract", "id", "producer")), code,
          "Package contract, ID, producer or run date mismatch")
    product = _object(release["product"], code, "product")
    _text(product.get("summary"), code, "product.summary")
    _need({k: v for k, v in product.items() if k != "summary"} == expected["product"], code, "Wrong product")
    campaign = _object(release["campaign"], code, "campaign")
    _need(campaign == expected["campaign"] and type(campaign.get("day")) is int
          and type(campaign.get("days")) is int and type(campaign.get("final")) is bool
          and type(campaign.get("rebuild")) is bool, "CAMPAIGN_MISMATCH", "Wrong campaign date, day or final status")
    steps = _object(release["steps"], code, "steps")
    _need(release["fixture"] is expected["fixture"] and
          release.get("private_rehearsal") is expected.get("private_rehearsal") and steps.keys() == expected["steps"].keys()
          and all(steps[k] is v for k, v in expected["steps"].items()),
          "MODE_MISMATCH", "Fixture marker or publishing steps do not match the requested mode")
    review = release["review"]
    _review(review)
    _need(review.keys() <= {"verdict", "by", "summary", "scope_id", "verification_id", "installer_sha256",
                            "review_receipt"}, code, "Unrecognized review field")
    if "by" in review:
        _text(review["by"], code, "review.by")

    _need(set(os.listdir(root)) == {"files", "notes", "release.json"}, code,
          "Package contains missing or undeclared entries")
    installers = []
    note_roles = set()
    for kind, roles in _ROLES.items():
        entries = release[kind]
        _need(isinstance(entries, list), code, f"{kind} must be a list of references")
        with _directory(kind, root) as directory:
            names, folded = set(), set()
            for entry in entries:
                _need(isinstance(entry, dict) and entry.keys() == _REF_KEYS | {"role"}
                      and isinstance(entry["role"], str) and entry["role"] in roles,
                      code, f"Invalid {kind} reference or role")
                ref = {k: entry[k] for k in _REF_KEYS}
                role = entry["role"]
                parts = _ref_parts(ref, extensions if role == "installer" else None)
                _need(len(parts) == 2 and parts[0] == kind and parts[1].casefold() not in folded,
                      code, f"Wrong directory or duplicate reference: {ref['path']!r}")
                names.add(parts[1])
                folded.add(parts[1].casefold())
                if kind == "notes":
                    _need(role not in note_roles, code, f"Duplicate note role: {role}")
                    note_roles.add(role)
                if role == "installer":
                    installers.append(ref)
                _verify_ref(root, parts, ref)
            _need(set(os.listdir(directory)) == names, code, f"Missing or undeclared entries in {kind}/")
            _check_link(root, kind, directory)
    _need(len(installers) == 1, code, "A package needs exactly one installer")
    _need(installers[0]["sha256"] == review["installer_sha256"], "REVIEW_BINDING", "Installer differs from the PASS review")
    closeout = {"review", "outcome"}
    _need("changelog" in note_roles and note_roles & closeout == (closeout if campaign["final"] else set()),
          code, "Changelog is required; product review and lessons are required only on Day 7")
    return release


def _read_at(outbox: int, expected: dict, manifest_sha: str, extensions: tuple[str, ...]) -> dict:
    name = expected["id"]
    # An exact spelling matters on case-insensitive filesystems, too.
    with os.scandir(outbox) as entries:
        _need(any(entry.name == name for entry in entries), "PACKAGE_ID", "No package with the exact ID exists")
    with _directory(name, outbox) as directory:
        release = _read_manifest(directory, expected, manifest_sha, extensions)
        _check_link(outbox, name, directory)
        return release


def _package_extensions(expected: dict, mode: str) -> tuple[str, ...]:
    return (".dmg", ".zip") if expected.get("private_rehearsal") is True else _EXTENSIONS[mode]


def read_package(outbox: Path, package: dict, *, run: dict, campaign: dict, mode: str) -> dict:
    """Read and revalidate a package against a separately trusted manifest pin."""
    expected = _expected(run, campaign, mode)
    _need(isinstance(package, dict) and package.keys() == {"id", "manifest_sha256"}
          and package["id"] == expected["id"] and _digest(package["manifest_sha256"]),
          "PACKAGE_PIN", "Expected the exact package ID and lowercase manifest SHA-256")
    with _checked_io(), _directory(outbox) as directory:
        return _read_at(directory, expected, package["manifest_sha256"], _package_extensions(expected, mode))


@contextmanager
def _new_file(directory: int, name: str):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=directory), "wb") as stream:
        yield stream
        stream.flush()
        os.fsync(stream.fileno())


def _stage(outbox: int, package_id: str) -> str:
    for _ in range(10):
        name = f".{package_id}.stage-{secrets.token_hex(8)}"
        try:
            os.mkdir(name, 0o700, dir_fd=outbox)
        except FileExistsError:
            continue
        return name
    raise EvidenceError("ARTIFACT_IO", "Could not allocate a distinct staging directory")


def _publish(outbox: int, stage: str, package_id: str) -> None:
    # os.rename() can replace an existing empty directory. Use the kernel's
    # exclusive variant on both platforms, with no check-and-rename fallback.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, flag = getattr(libc, "renameatx_np", None), 0x00000004  # RENAME_EXCL
    else:
        rename, flag = getattr(libc, "renameat2", None), 1  # Linux RENAME_NOREPLACE
    if rename is None:
        raise EvidenceError("ATOMIC_PUBLISH_UNAVAILABLE", "No exclusive directory rename on this platform")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(outbox, os.fsencode(stage), outbox, os.fsencode(package_id), flag):
        err = ctypes.get_errno()
        if err in (errno.ENOSYS, errno.ENOTSUP, errno.EINVAL):
            raise EvidenceError("ATOMIC_PUBLISH_UNAVAILABLE", "Outbox does not support exclusive directory rename")
        raise OSError(err, os.strerror(err), package_id)


def seal_package(outbox: Path, *, run: dict, campaign: dict, scope: dict, verification: dict,
                 verification_dir: Path, review: dict, final: dict, mode: str, now: str) -> dict:
    """Publish one fully checked directory without replacing any existing name.

    Identical sealed bytes are idempotent. A different package under the same ID
    leaves both the published entry and the new hidden candidate untouched.
    """
    expected = _expected(run, campaign, mode)
    created_at = _timestamp(now)
    final = _object(final, "OUTCOME_INVALID", "final")
    day, day7 = expected["campaign"]["day"], expected["campaign"]["final"]
    final_day = final.get("day", day)
    _need(type(final_day) is int and final_day == day and final.get("final", day7) is day7
          and final.get("date", run["date"]) == run["date"],
          "OUTCOME_INVALID", "Final outcome belongs to a different day or date")
    notes = _notes(final, day7)
    summary = _text(final.get("summary"), "OUTCOME_INVALID", "final.summary")
    extensions = _package_extensions(expected, mode)
    installer = _object(verification, "VERIFICATION_INVALID", "verification").get("installer")
    parts = _ref_parts(installer, extensions)
    name = parts[-1]
    bound = _bound_review(scope, verification, review, expected, installer)
    package_id = expected["id"]

    with _checked_io(), _directory(verification_dir, trusted_alias=True) as source:
        outbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _directory(outbox) as destination:
            stage = _stage(destination, package_id)
            cleanup = True
            staged = None
            try:
                with _directory(stage, destination) as directory:
                    staged = os.fstat(directory)
                    os.mkdir("files", 0o700, dir_fd=directory)
                    os.mkdir("notes", 0o700, dir_fd=directory)
                    with _directory("files", directory) as files:
                        with _new_file(files, name) as stream:
                            _verify_ref(source, parts, installer, sink=stream)
                        os.fsync(files)
                    note_refs = []
                    with _directory("notes", directory) as notes_dir:
                        for note_name, (role, data) in notes.items():
                            with _new_file(notes_dir, note_name) as stream:
                                stream.write(data)
                            note_refs.append({"path": f"notes/{note_name}", "role": role, "bytes": len(data),
                                              "sha256": hashlib.sha256(data).hexdigest()})
                        os.fsync(notes_dir)
                    manifest = {**expected, "created_at": created_at,
                                "product": {**expected["product"], "summary": summary},
                                "review": {**bound, "by": "Venture Loop review worker"},
                                "files": [{**installer, "path": f"files/{name}", "role": "installer"}],
                                "notes": note_refs}
                    data = _json_bytes(manifest)
                    manifest_sha = hashlib.sha256(data).hexdigest()
                    with _new_file(directory, "release.json") as stream:
                        stream.write(data)
                    _read_manifest(directory, expected, manifest_sha, extensions)
                    os.fsync(directory)
                    _check_link(destination, stage, directory)
                    try:
                        _publish(destination, stage, package_id)
                    except OSError as exc:
                        if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                            raise
                        try:
                            _read_at(destination, expected, manifest_sha, extensions)
                        except (EvidenceError, OSError) as conflict:
                            cleanup = False
                            raise EvidenceError("PACKAGE_CONFLICT", f"{package_id} already exists and differs; "
                                                f"candidate retained as {stage!r}") from conflict
                    else:
                        cleanup = False  # The staging name no longer belongs to us.
                    os.fsync(destination)
            finally:
                if cleanup and staged is not None:
                    try:
                        linked = os.stat(stage, dir_fd=destination, follow_symlinks=False)
                    except OSError:
                        pass
                    else:
                        if os.path.samestat(staged, linked):
                            shutil.rmtree(stage, ignore_errors=True, dir_fd=destination)
    return {"id": package_id, "manifest_sha256": manifest_sha}
