"""Persistent checkpoints for independent, agent-authored workflows. No work is executed.

Run ``python3 -m venture_loop.loops [--root DIR] COMMAND`` (a dispatcher
can call ``main`` with the arguments after ``loops``). The default root is
``.agent-loops``. Use a dedicated, owner-only directory outside any release
outbox; use canonical paths, not symlinks. The private ``.loops.sqlite3``
journal is separate from the Venture Studio runner. This is a local ledger,
not a security boundary against another writer using the same OS account.

Commands (all output, including help, is one JSON object with ``ok``):
  new SLUG --objective TEXT [--template durable-task|recurring-review]
  ensure SLUG --objective TEXT [--template durable-task|recurring-review]
  list | validate SLUG | graph SLUG
  start SLUG | tick [SLUG] | status SLUG | next SLUG
  advance SLUG --token TOKEN --route OUTCOME --evidence TEXT [--human-approved]
  history SLUG [--run RUN_ID] [--before SEQ] [--limit N]

``new`` refuses an existing definition. ``ensure`` compares the exact
objective; the template is only used for creation. Neither starts a run.
``graph``/``validate`` read the editable file; admitted runs use its exact
stored bytes, even if it was edited or removed. ``status`` projects the
active/latest run (or idle); ``next`` requires an active run. An active
projection has flat ``run_id``, ``definition_hash``, ``objective``, ``node``,
``kind``, ``instruction``, ``routes``, ``visit``, ``max_visits``, and ``token``.
Read these and history, do work separately, then advance with observed evidence.
Evidence is stored as text: up to 500 input characters, with control characters
removed and whitespace collapsed. Do not include secrets or raw logs.
Tokens identify a run revision, not a person. History is oldest-first within
the newest page (100 events by default, up to 200); pass ``next_before`` back
as ``--before`` to page earlier. Failures have ``error.code`` and
``error.message`` (exit 2 for usage, 1 for other errors).

Definition ``<slug>.toml`` example (schema 1; schedule is optional):

    schema = 1
    objective = "Write a defensible proposal"
    start = "plan"
    [schedule]
    enabled = false
    daily = "09:00"
    timezone = "Etc/UTC"
    [[nodes]]
    id = "plan"
    kind = "task"
    instruction = "Record concrete milestones and evidence checks."
    max_visits = 1
    routes = { ready = "@done", blocked = "@held" }

Slugs/node IDs are 1–64 lowercase ASCII letters, digits, underscores or
hyphens, starting with a letter/digit. Route names also allow uppercase.
Node kinds are task, review and approval. Every node must be reachable and
have a path to @done or @held. Entry (including the initial node) counts
as a visit: 1 by default, at most 16 per node. A route into a node whose
limit is spent ends the run held with reason ``visit_limit``. An approval
node's case-sensitive ``approved`` route needs ``--human-approved``. This
flag is an operator assertion, not identity or authorization proof.

``start`` is an explicit manual admission: it reuses an active run, but
may start anew after either terminal state. ``tick`` admits at most one
scheduled run per loop per *current* local date at or after the configured
minute, never backfills earlier dates, and never starts over an active or
held run. Only ``enabled = true`` opts in; both templates ship unscheduled
or disabled. Missing DST wall times are skipped; repeated times are due
from the first occurrence. Manual starts do not consume a scheduled slot.
An all-loop tick reports per-loop results, with nonzero exit on any error;
other valid loops may still be admitted. No command invokes a worker,
model, shell, hook, external service, or the campaign runner.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import sqlite3
import stat
import tomllib
import unicodedata
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, time, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_ROUTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_ZONE = re.compile(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*")
_RUN_ID = re.compile(r"[0-9a-f]{32}")
_TOKEN = re.compile(r"[0-9a-f]{64}")
_TERMINALS = {"@done", "@held"}
_MAX_SOURCE = 256 * 1024
_MAX_TEXT = 4_000
_MAX_EVIDENCE = 500
_MAX_VISITS = 16
_DATABASE = ".loops.sqlite3"
_APPLICATION_ID = 0x4C4F4F50  # LOOP
_DB_VERSION = 1


class LoopError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)

    def data(self) -> dict:
        return {"code": self.code, "message": str(self)[:500]}


def _check(ok: bool, message: str) -> None:
    if not ok:
        raise LoopError("invalid_definition", message)


def _fields(table: object, required: set[str], optional: set[str], where: str) -> None:
    _check(isinstance(table, dict), f"{where} must be a table")
    keys = set(table)
    _check(required <= keys, f"{where}: missing {', '.join(sorted(required - keys))}")
    _check(keys <= required | optional, f"{where}: unknown {', '.join(sorted(keys - required - optional))}")


def _matches(pattern: re.Pattern, value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _text(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= _MAX_TEXT and bool(value.strip())
            and all(ch in "\t\n\r" or unicodedata.category(ch) not in {"Cc", "Cs"} for ch in value))


@dataclass(frozen=True)
class _Definition:
    source: bytes
    digest: str
    objective: str
    start: str
    nodes: dict[str, dict]
    schedule: dict | None

    def graph(self) -> dict:
        return {"schema": 1, "definition_hash": self.digest, "objective": self.objective,
                "start": self.start, "nodes": list(self.nodes.values()), "schedule": self.schedule}


def _zone(name: str) -> tzinfo:
    _check(_matches(_ZONE, name) and len(name) <= 100, "schedule.timezone must name an installed IANA zone")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        # Some Python distributions search only their bundled (partial) tzdb.
        # Fall back to the OS database without mutating the calling process's TZPATH.
        if name in ("Etc/UTC", "UTC"):
            return UTC
        try:
            with (Path("/usr/share/zoneinfo") / name).open("rb") as handle:
                return ZoneInfo.from_file(handle, key=name)
        except (OSError, ValueError) as exc:
            raise LoopError("invalid_definition", "schedule.timezone must name an installed IANA zone") from exc


def _definition(source: bytes, *, check_zone: bool = True) -> _Definition:
    _check(len(source) <= _MAX_SOURCE, "Definition exceeds 256 KiB")
    try:
        data = tomllib.loads(source.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise LoopError("invalid_definition", f"Invalid UTF-8 TOML: {exc}") from exc
    _fields(data, {"schema", "objective", "start", "nodes"}, {"schedule"}, "definition")
    _check(type(data["schema"]) is int and data["schema"] == 1, "schema must be 1")
    _check(_text(data["objective"]), "objective must be nonblank text up to 4000 characters")
    _check(_matches(_ID, data["start"]), "start must name a node ID")
    schedule = data.get("schedule")
    if schedule is not None:
        _fields(schedule, {"daily", "timezone"}, {"enabled"}, "schedule")
        enabled = schedule.get("enabled", False)
        _check(type(enabled) is bool, "schedule.enabled must be a boolean")
        _check(_matches(_CLOCK, schedule["daily"]), "schedule.daily must be a quoted 24-hour HH:MM")
        _check(_matches(_ZONE, schedule["timezone"]) and len(schedule["timezone"]) <= 100,
               "schedule.timezone must name an installed IANA zone")
        if check_zone:
            _zone(schedule["timezone"])
        schedule = {**schedule, "enabled": enabled}
    _check(isinstance(data["nodes"], list) and 1 <= len(data["nodes"]) <= 64,
           "Specify 1–64 nodes with [[nodes]]")
    nodes = {}
    for node in data["nodes"]:
        _fields(node, {"id", "kind", "instruction", "routes"}, {"max_visits"}, "node")
        nid = node["id"]
        _check(_matches(_ID, nid) and nid not in nodes, "Each node needs a unique, valid ID")
        _check(node["kind"] in ("task", "review", "approval"), f"{nid}: invalid node kind")
        _check(_text(node["instruction"]), f"{nid}: instruction must be nonblank text up to 4000 characters")
        cap = node.get("max_visits", 1)
        _check(type(cap) is int and 1 <= cap <= _MAX_VISITS, f"{nid}: max_visits must be 1–{_MAX_VISITS}")
        routes = node["routes"]
        _check(isinstance(routes, dict) and 1 <= len(routes) <= 16, f"{nid}: provide 1–16 named routes")
        for outcome, destination in routes.items():
            _check(_matches(_ROUTE, outcome) and isinstance(destination, str), f"{nid}: invalid route")
        _check(node["kind"] != "approval" or "approved" in routes, f"{nid}: approval requires an approved route")
        nodes[nid] = {**node, "max_visits": cap}
    start = data["start"]
    _check(start in nodes, "Start node is missing")
    edges = {nid: set(node["routes"].values()) for nid, node in nodes.items()}
    for nid, targets in edges.items():
        missing = targets - nodes.keys() - _TERMINALS
        _check(not missing, f"{nid}: unknown route destination(s): {', '.join(sorted(missing))}")
    reachable = set()
    pending = [start]
    while pending:
        nid = pending.pop()
        if nid not in reachable:
            reachable.add(nid)
            pending.extend(edges[nid] - _TERMINALS)
    _check(reachable == nodes.keys(), f"Unreachable node(s): {', '.join(sorted(nodes.keys() - reachable))}")
    can_exit = set(_TERMINALS)
    while True:
        previous = len(can_exit)
        can_exit.update(nid for nid, targets in edges.items() if targets & can_exit)
        if len(can_exit) == previous:
            break
    _check(nodes.keys() <= can_exit, f"No path to @done or @held from: {', '.join(sorted(nodes.keys() - can_exit))}")
    return _Definition(source, hashlib.sha256(source).hexdigest(), data["objective"], start, nodes, schedule)


_TEMPLATES = {
    "durable-task": (
        ("plan", "task", "Break the objective into small milestones. Record constraints, the first deliverable, and concrete acceptance checks.",
         1, {"ready": "work", "blocked": "@held"}),
        ("work", "task", "Complete the planned work separately. Record the deliverable and observed checks; do not claim unverified work.",
         1, {"ready": "review", "blocked": "@held"}),
        ("review", "review", "Review the latest result against the planned checks. Give concrete findings; request revision when a check fails.",
         3, {"pass": "approval", "revise": "revise", "blocked": "@held"}),
        ("revise", "task", "Address the review findings and rerun the relevant checks. Return for a fresh review.",
         2, {"ready": "review", "blocked": "@held"}),
        ("approval", "approval", "Ask the human to review the result and evidence. Record their actual decision; do not infer approval.",
         1, {"approved": "@done", "rejected": "@held"}),
    ),
    "recurring-review": (
        ("collect", "task", "Gather fresh evidence for the objective and distinguish observations from unknowns.",
         1, {"ready": "review", "blocked": "@held"}),
        ("review", "review", "Compare the evidence with the objective. Record checks passed, open issues, and the next decision.",
         3, {"pass": "@done", "revise": "revise", "blocked": "@held"}),
        ("revise", "task", "Fill the evidence gaps called out in review, then request a fresh review.",
         2, {"ready": "review", "blocked": "@held"}),
    ),
}


def _scaffold(objective: str, template: str) -> bytes:
    def quote(text: str) -> str:
        return json.dumps(text, ensure_ascii=False)  # TOML basic string escapes used by these values

    nodes = _TEMPLATES[template]
    lines = ["# Instructions are text, not commands. Edit and validate before starting a run.",
             "schema = 1", f"objective = {quote(objective)}", f"start = {quote(nodes[0][0])}"]
    if template == "recurring-review":
        lines += ["", "[schedule]", "enabled = false # Explicitly opt in after choosing your local time and zone.",
                  'daily = "09:00"', 'timezone = "Etc/UTC"']
    for nid, kind, instruction, cap, routes in nodes:
        edges = ", ".join(f"{key} = {quote(value)}" for key, value in routes.items())
        lines += ["", "[[nodes]]", f"id = {quote(nid)}", f"kind = {quote(kind)}",
                  f"instruction = {quote(instruction)}", f"max_visits = {cap}", f"routes = {{ {edges} }}"]
    return ("\n".join(lines) + "\n").encode("utf-8")


@dataclass(frozen=True)
class _Root:
    path: Path
    fd: int

    def regular(self, name: str, *, private: bool = False) -> os.stat_result | None:
        try:
            info = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise LoopError("unsafe_path", f"{name} must be a regular file, not a symlink")
        if private and (info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1):
            raise LoopError("unsafe_path", f"{name} must be owner-only and not hard-linked")
        return info

    def slugs(self) -> list[str]:
        result = []
        for name in os.listdir(self.fd):
            if name.endswith(".toml") and _ID.fullmatch(name[:-5]):
                try:
                    info = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    result.append(name[:-5])
        return sorted(result)


@contextmanager
def _root(path: Path, *, create: bool = False):
    if ".." in path.parts or "\0" in str(path):
        raise LoopError("unsafe_path", "--root may not contain '..' or NUL")
    path = path.absolute()  # Do not resolve away symlinks before checking components.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    yield None
                    return
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise LoopError("unsafe_path", "Use a dedicated, owned, private --root directory (chmod 700)")
        yield _Root(path, fd)
    finally:
        os.close(fd)


def _read_definition(root: _Root | None, slug: str) -> _Definition:
    name = f"{slug}.toml"
    if root is None or root.regular(name) is None:
        raise LoopError("not_found", f"No definition for {slug}")
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root.fd)
    except FileNotFoundError as exc:
        raise LoopError("not_found", f"No definition for {slug}") from exc
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise LoopError("unsafe_path", f"{name} must be a regular file")
        return _definition(handle.read(_MAX_SOURCE + 1))


def _install(root: _Root, name: str, source: bytes) -> bool:
    # Publish a complete file without replacing an editor's (or another ensure's) file.
    tmp = f".draft-{uuid.uuid4().hex}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=root.fd)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(source)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, name, src_dir_fd=root.fd, dst_dir_fd=root.fd, follow_symlinks=False)
        except FileExistsError:
            return False
    finally:
        os.unlink(tmp, dir_fd=root.fd)
    os.fsync(root.fd)
    return True


def _scaffold_loop(root: _Root, slug: str, objective: str, template: str, ensure: bool) -> dict:
    name = f"{slug}.toml"
    existing = root.regular(name)
    created = False
    if existing is None:
        definition = _definition(_scaffold(objective, template))
        created = _install(root, name, definition.source)
    if not created:
        if not ensure:
            raise LoopError("conflict", f"{slug} already exists; use ensure to keep the existing definition")
        definition = _read_definition(root, slug)
        if definition.objective != objective:
            raise LoopError("conflict", f"{slug} already has a different objective")
    return {"slug": slug, "created": created, "objective": definition.objective, "definition_hash": definition.digest}


_SCHEMA = (
    """CREATE TABLE runs (
        seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL UNIQUE, slug TEXT NOT NULL,
        definition BLOB NOT NULL, definition_hash TEXT NOT NULL,
        trigger TEXT NOT NULL CHECK (trigger IN ('manual','scheduled')), scheduled_date TEXT,
        status TEXT NOT NULL CHECK (status IN ('active','held','done')),
        node TEXT, revision INTEGER NOT NULL CHECK (revision >= 1), reason TEXT,
        started_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        CHECK ((status = 'active') = (node IS NOT NULL)),
        CHECK ((trigger = 'scheduled') = (scheduled_date IS NOT NULL)),
        UNIQUE (slug, scheduled_date)
    )""",
    "CREATE UNIQUE INDEX one_active ON runs(slug) WHERE status = 'active'",
    "CREATE INDEX runs_by_slug ON runs(slug, seq)",
    """CREATE TABLE events (
        seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(run_id),
        at TEXT NOT NULL, event TEXT NOT NULL CHECK (event IN ('started','advanced')),
        node TEXT, route TEXT, destination TEXT, target TEXT NOT NULL,
        evidence TEXT, human_approved INTEGER NOT NULL CHECK (human_approved IN (0,1)), reason TEXT
    )""",
    "CREATE INDEX visits ON events(run_id, target)",
    "CREATE INDEX events_by_run ON events(run_id, seq)",
)


@contextmanager
def _journal(root: _Root | None, *, write: bool = False, create: bool = False):
    if root is None:
        yield None
        return
    existing = root.regular(_DATABASE, private=True)
    if existing is None and not create:
        yield None
        return
    root.regular(_DATABASE + "-journal", private=True)
    for suffix in ("-wal", "-shm"):
        if root.regular(_DATABASE + suffix, private=True) is not None:
            raise LoopError("journal_format", "Unexpected WAL sidecar; this ledger uses DELETE mode")
    if existing is None:
        try:
            os.close(os.open(_DATABASE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=root.fd))
        except FileExistsError:
            pass
        root.regular(_DATABASE, private=True)
    # SQLite takes a pathname, not a dirfd. The checked private tree must remain
    # under the caller's control; refuse a root that changed during preparation.
    if not os.path.samestat(os.fstat(root.fd), root.path.lstat()):
        raise LoopError("unsafe_path", "Loop root changed while opening its journal")
    uri = (root.path / _DATABASE).as_uri() + ("?mode=rw" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA temp_store = MEMORY")
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = FULL" if write else "PRAGMA query_only = ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            app = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise LoopError("journal_format", "Expected the loop journal's DELETE mode")
            if (app, version) == (0, 0) and db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone() is None:
                if create:  # A new (or interrupted first-use) empty journal.
                    for statement in _SCHEMA:
                        db.execute(statement)
                    db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
                    db.execute(f"PRAGMA user_version = {_DB_VERSION}")
                else:
                    yield None
                    return
            elif (app, version) != (_APPLICATION_ID, _DB_VERSION):
                raise LoopError("journal_format", "Not a supported loop journal")
            yield db
            db.execute("COMMIT")
        finally:
            if db.in_transaction:
                db.execute("ROLLBACK")


def _latest(db: sqlite3.Connection | None, slug: str) -> sqlite3.Row | None:
    return None if db is None else db.execute(
        "SELECT * FROM runs WHERE slug=? ORDER BY seq DESC LIMIT 1", (slug,)).fetchone()


def _pinned(run: sqlite3.Row) -> _Definition:
    raw = run["definition"]
    if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != run["definition_hash"]:
        raise LoopError("journal_format", "Pinned definition does not match its hash")
    return _definition(raw, check_zone=False)


def _visits(db: sqlite3.Connection, run_id: str, node: str) -> int:
    return db.execute("SELECT count(*) FROM events WHERE run_id=? AND target=?", (run_id, node)).fetchone()[0]


def _token(run: sqlite3.Row) -> str:
    # An opaque representation of the stable run ID and strictly increasing revision.
    return hashlib.sha256(f"{run['run_id']}:{run['revision']}".encode("ascii")).hexdigest()


def _view(db: sqlite3.Connection, run: sqlite3.Row, definition: _Definition | None = None) -> dict:
    definition = definition or _pinned(run)
    data = {key: run[key] for key in ("slug", "run_id", "status", "definition_hash", "trigger", "scheduled_date",
                                     "started_at", "updated_at", "reason", "node")}
    data.update(objective=definition.objective, instruction=None, token=None)
    if run["status"] == "active":
        node = definition.nodes[run["node"]]
        data.update({key: node[key] for key in ("kind", "instruction", "routes", "max_visits")})
        data.update(visit=_visits(db, run["run_id"], run["node"]), token=_token(run))
    return data


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _admit(root: _Root, slug: str, definition: _Definition, now: datetime, scheduled_date: str | None = None) -> dict:
    stamp = now.isoformat(timespec="microseconds")
    with _journal(root, write=True, create=True) as db:
        previous = _latest(db, slug)
        if scheduled_date is not None:
            result = {"slug": slug, "scheduled_date": scheduled_date}
            if previous is not None and previous["status"] in ("active", "held"):
                return {**result, "result": previous["status"], "run_id": previous["run_id"]}
            same_day = db.execute("SELECT run_id FROM runs WHERE slug=? AND scheduled_date=?",
                                  (slug, scheduled_date)).fetchone()
            if same_day is not None:
                return {**result, "result": "already_admitted", "run_id": same_day["run_id"]}
        elif previous is not None and previous["status"] == "active":
            return {**_view(db, previous), "created": False}
        run_id = uuid.uuid4().hex
        db.execute("""INSERT INTO runs (run_id, slug, definition, definition_hash, trigger, scheduled_date,
                    status, node, revision, started_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'active', ?, 1, ?, ?)""",
                   (run_id, slug, definition.source, definition.digest, "scheduled" if scheduled_date else "manual",
                    scheduled_date, definition.start, stamp, stamp))
        db.execute("INSERT INTO events (run_id, at, event, target, human_approved) VALUES (?, ?, 'started', ?, 0)",
                   (run_id, stamp, definition.start))
        data = _view(db, _latest(db, slug), definition)
        return {**data, "result": "admitted"} if scheduled_date is not None else {**data, "created": True}


def _start(root: _Root | None, slug: str) -> dict:
    with _journal(root) as db:
        run = _latest(db, slug)
        if run is not None and run["status"] == "active":
            return {**_view(db, run), "created": False}
    definition = _read_definition(root, slug)
    return _admit(root, slug, definition, _utc_now())


def _tick_one(root: _Root | None, slug: str, now: datetime) -> dict:
    definition = _read_definition(root, slug)
    schedule = definition.schedule
    if schedule is None or not schedule["enabled"]:
        return {"slug": slug, "result": "disabled"}
    zone = _zone(schedule["timezone"])
    day = now.astimezone(zone).date()
    wall = datetime.combine(day, time.fromisoformat(schedule["daily"]))
    due = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
    result = {"slug": slug, "scheduled_date": day.isoformat()}
    if due.astimezone(zone).replace(tzinfo=None) != wall:
        return {**result, "result": "nonexistent_time"}
    if now < due:
        return {**result, "result": "not_due"}
    return _admit(root, slug, definition, now, day.isoformat())


def _status(root: _Root | None, slug: str, *, require_active: bool = False) -> dict:
    with _journal(root) as db:
        run = _latest(db, slug)
        if run is not None:
            if require_active and run["status"] != "active":
                raise LoopError("no_active_run", "No active run; see status or start a run explicitly")
            return _view(db, run)
    definition = _read_definition(root, slug)
    if require_active:
        raise LoopError("no_active_run", "No active run; start a run explicitly or wait for a scheduled tick")
    return {"slug": slug, "status": "idle", "run_id": None, "node": None, "instruction": None, "token": None,
            "objective": definition.objective, "definition_hash": definition.digest}


def _evidence(text: str) -> str:
    if len(text) > _MAX_EVIDENCE:
        raise LoopError("invalid_evidence", f"Evidence must be at most {_MAX_EVIDENCE} characters")
    text = " ".join("".join(" " if unicodedata.category(ch) in {"Cc", "Cf", "Cs"} else ch
                            for ch in text).split())
    if not text:
        raise LoopError("invalid_evidence", "Provide short, observed evidence, not blank text")
    return text


def _advance(root: _Root | None, slug: str, token: str, route: str, evidence: str, human_approved: bool) -> dict:
    with _journal(root, write=True) as db:
        run = _latest(db, slug)
        if run is None or run["status"] != "active" or _token(run) != token:
            raise LoopError("stale_token", "Token does not match an active checkpoint; read next again")
        definition = _pinned(run)
        current = definition.nodes[run["node"]]
        destination = current["routes"].get(route)
        if destination is None:
            raise LoopError("invalid_route", f"{route} is not a route on the current checkpoint")
        needs_approval = current["kind"] == "approval" and route == "approved"
        if needs_approval and not human_approved:
            raise LoopError("approval_required", "Use --human-approved only to assert an observed human approval")
        if human_approved and not needs_approval:
            raise LoopError("unexpected_approval", "--human-approved only applies to an approval node's approved route")
        target, reason = destination, "hold_route" if destination == "@held" else None
        if target not in _TERMINALS and _visits(db, run["run_id"], target) >= definition.nodes[target]["max_visits"]:
            target, reason = "@held", "visit_limit"
        status = target[1:] if target in _TERMINALS else "active"
        stamp = _utc_now().isoformat(timespec="microseconds")
        changed = db.execute("""UPDATE runs SET status=?, node=?, revision=revision+1, reason=?, updated_at=?
                                WHERE run_id=? AND node=? AND revision=? AND status='active'""",
                             (status, target if status == "active" else None, reason, stamp,
                              run["run_id"], run["node"], run["revision"])).rowcount
        if changed != 1:
            raise LoopError("stale_token", "Checkpoint changed; read next again")
        db.execute("""INSERT INTO events (run_id, at, event, node, route, destination, target, evidence, human_approved, reason)
                      VALUES (?, ?, 'advanced', ?, ?, ?, ?, ?, ?, ?)""",
                   (run["run_id"], stamp, run["node"], route, destination, target, evidence, human_approved, reason))
        return _view(db, _latest(db, slug), definition)


def _history(root: _Root | None, slug: str, run_id: str | None, before: int | None, limit: int) -> dict:
    with _journal(root) as db:
        if run_id is not None:
            if db is None or db.execute("SELECT 1 FROM runs WHERE slug=? AND run_id=?", (slug, run_id)).fetchone() is None:
                raise LoopError("not_found", "No run with that exact ID for this loop")
        elif _latest(db, slug) is None:
            _read_definition(root, slug)
        rows = [] if db is None else db.execute(
            """SELECT e.*, r.trigger, r.scheduled_date, r.definition_hash
               FROM events e JOIN runs r ON r.run_id=e.run_id
               WHERE r.slug=? AND (? IS NULL OR e.run_id=?) AND (? IS NULL OR e.seq<?)
               ORDER BY e.seq DESC LIMIT ?""", (slug, run_id, run_id, before, before, limit + 1)).fetchall()
    page = [dict(row, human_approved=bool(row["human_approved"])) for row in reversed(rows[:limit])]
    return {"slug": slug, "events": page, "next_before": page[0]["seq"] if len(rows) > limit else None}


class _Help(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs, allow_abbrev=False)

    def error(self, message: str) -> None:
        raise LoopError("usage", message)

    def print_help(self, file=None) -> None:
        raise _Help(self.format_help())


def _parser() -> _Parser:
    parser = _Parser(prog="python3 -m venture_loop loops", description="Private checkpoint ledger; never executes work")
    parser.add_argument("--root", type=Path, default=Path(".agent-loops"), help="private loop directory (default .agent-loops)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for command, help_text in (("new", "scaffold a new workflow"), ("ensure", "scaffold or keep an existing workflow")):
        item = sub.add_parser(command, help=help_text)
        item.add_argument("slug")
        item.add_argument("--objective", required=True)
        item.add_argument("--template", choices=tuple(_TEMPLATES), default="durable-task")
    sub.add_parser("list", help="list loop slugs")
    for command, help_text in (("validate", "validate the editable definition"), ("graph", "show the editable graph"),
                               ("start", "admit a manual run"), ("status", "show the active/latest run"),
                               ("next", "read the active checkpoint and CAS token")):
        sub.add_parser(command, help=help_text).add_argument("slug")
    sub.add_parser("tick", help="admit due recurring runs, without doing work").add_argument("slug", nargs="?")
    advance = sub.add_parser("advance", help="record observed evidence and take a named route")
    advance.add_argument("slug")
    advance.add_argument("--token", required=True)
    advance.add_argument("--route", required=True)
    advance.add_argument("--evidence", required=True)
    advance.add_argument("--human-approved", action="store_true", help="operator assertion, not identity or authorization proof")
    history = sub.add_parser("history", help="read run and transition events")
    history.add_argument("slug")
    history.add_argument("--run", metavar="RUN_ID", help="filter by exact run ID")
    history.add_argument("--before", type=int, metavar="SEQ", help="exclusive event sequence for paging backwards")
    history.add_argument("--limit", type=int, default=100, help="number of events, from 1 to 200 (default 100)")
    return parser


def _error(exc: Exception) -> LoopError:
    if isinstance(exc, LoopError):
        return exc
    if isinstance(exc, sqlite3.Error):
        if (getattr(exc, "sqlite_errorcode", 0) & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return LoopError("journal_busy", "Loop journal is busy; retry the command")
        return LoopError("journal_error", f"Cannot access the loop journal: {exc}")
    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
        return LoopError("unsafe_path", "Loop paths must not contain symlinks or non-directory ancestors")
    return LoopError("io_error", f"Loop filesystem operation failed: {exc.strerror or exc}")


def _dispatch(args: argparse.Namespace) -> dict:
    command, slug = args.command, getattr(args, "slug", None)
    if slug is not None and not _ID.fullmatch(slug):
        raise LoopError("invalid_slug", "Use a 1–64 character lowercase slug starting with a letter or digit")
    create = command in ("new", "ensure")
    if create and not _text(args.objective):
        raise LoopError("invalid_objective", "Objective must be nonblank text up to 4000 characters")
    if command == "history":
        if args.run is not None and not _RUN_ID.fullmatch(args.run):
            raise LoopError("usage", "--run must be an exact 32-digit lowercase hexadecimal run ID")
        if not 1 <= args.limit <= 200 or args.before is not None and not 1 <= args.before < 2**63:
            raise LoopError("usage", "Use --limit 1–200 and a positive --before sequence (if supplied)")
    if command == "advance":
        if not _TOKEN.fullmatch(args.token):
            raise LoopError("invalid_token", "Use the unmodified token from next")
        if not _ROUTE.fullmatch(args.route):
            raise LoopError("invalid_route", "Use an exact route name from the current checkpoint")
        evidence = _evidence(args.evidence)
    with _root(args.root, create=create) as root:
        if create:
            return _scaffold_loop(root, slug, args.objective, args.template, command == "ensure")
        if command == "list":
            return {"loops": root.slugs() if root is not None else []}
        if command in ("graph", "validate"):
            definition = _read_definition(root, slug)
            if command == "graph":
                return {"slug": slug, **definition.graph()}
            return {"slug": slug, "valid": True, "definition_hash": definition.digest, "nodes": len(definition.nodes)}
        if command == "start":
            return _start(root, slug)
        if command in ("status", "next"):
            return _status(root, slug, require_active=command == "next")
        if command == "advance":
            return _advance(root, slug, args.token, args.route, evidence, args.human_approved)
        if command == "history":
            return _history(root, slug, args.run, args.before, args.limit)
        now = _utc_now()
        if slug is not None:
            return {"loops": [_tick_one(root, slug, now)]}
        results = []
        for name in root.slugs() if root is not None else []:
            try:
                results.append(_tick_one(root, name, now))
            except (LoopError, OSError, sqlite3.Error) as exc:
                results.append({"slug": name, "error": _error(exc).data()})
        out = {"loops": results}
        if any("error" in result for result in results):
            out["error"] = LoopError("tick_failed", "Some loop definitions could not be evaluated").data()
        return out


def main(argv=None) -> int:
    try:
        data = _dispatch(_parser().parse_args(argv))
        code = int("error" in data)
    except _Help as exc:
        data, code = {"help": str(exc)}, 0
    except (LoopError, OSError, sqlite3.Error) as exc:
        error = _error(exc)
        data, code = {"error": error.data()}, 2 if error.code == "usage" else 1
    print(json.dumps({"ok": code == 0, **data}, ensure_ascii=True, allow_nan=False), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
