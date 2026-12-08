"""Single-host SQLite journal. Every action has a durable intent before dispatch."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path


class StateError(ValueError):
    pass


class Busy(StateError):
    pass


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    id TEXT PRIMARY KEY, start TEXT NOT NULL, days INTEGER NOT NULL, mode TEXT NOT NULL,
    slug TEXT, name TEXT, thesis TEXT, created_at TEXT NOT NULL,
    workflow_hash TEXT NOT NULL, workflow_source TEXT NOT NULL, commands_hash TEXT,
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL REFERENCES campaigns(id),
    date TEXT NOT NULL, day INTEGER NOT NULL, theme TEXT NOT NULL, lane TEXT NOT NULL,
    status TEXT NOT NULL, current_node TEXT, reason TEXT, uncertain INTEGER NOT NULL DEFAULT 0,
    started_at TEXT, updated_at TEXT NOT NULL, ended_at TEXT,
    UNIQUE(campaign_id, date, lane)
);
CREATE TABLE IF NOT EXISTS attempts (
    run_id TEXT NOT NULL REFERENCES runs(id), node TEXT NOT NULL, attempt INTEGER NOT NULL,
    invocation_id TEXT UNIQUE NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
    reason TEXT, summary TEXT, output TEXT,
    PRIMARY KEY(run_id, node, attempt)
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), at TEXT NOT NULL,
    node TEXT, type TEXT NOT NULL, message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id,seq);
"""


@contextmanager
def leader(root: Path):
    prepare_root(root)
    fd = os.open(root / "worker.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy("Another worker owns this state directory; no duplicate dispatch") from exc
        yield
    finally:
        os.close(fd)


def prepare_root(root: Path) -> None:
    if root.is_symlink():
        raise StateError("State directory must not be a symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    stat = root.stat()
    if not root.is_dir() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise StateError("Use a private, owned state directory (chmod 700)")


class State:
    def __init__(self, root: Path, *, writable: bool = False):
        self.root = root
        self.db: sqlite3.Connection | None = None
        path = root / "journal.sqlite3"
        if writable:
            prepare_root(root)
            if path.is_symlink():
                raise StateError("Journal must not be a symlink")
            self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
            path.chmod(0o600)
            self.db.execute("PRAGMA journal_mode = WAL")
            self.db.execute("PRAGMA synchronous = FULL")
            self.db.execute("PRAGMA foreign_keys = ON")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self.db.executescript("BEGIN IMMEDIATE;" + _SCHEMA + "PRAGMA user_version = 1; COMMIT;")
            elif version != 1:
                raise StateError(f"Unsupported journal schema {version}")
        elif path.is_file() and not path.is_symlink() and not root.is_symlink():
            self.db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, isolation_level=None, timeout=5)
            self.db.execute("PRAGMA query_only = ON")
        if self.db is not None:
            self.db.row_factory = sqlite3.Row

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.db is not None:
            self.db.close()

    @property
    def stop(self) -> Path:
        return self.root / "STOP"

    def stopped(self) -> bool:
        return os.path.lexists(self.stop)

    def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        return [] if self.db is None else [dict(row) for row in self.db.execute(sql, args)]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        rows = self.rows(sql, args)
        return rows[0] if rows else None

    @contextmanager
    def transaction(self, write: bool = True):
        if self.db is None:
            yield
            return
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def active(self) -> dict | None:
        return self.one("SELECT * FROM campaigns WHERE ended_at IS NULL ORDER BY created_at DESC LIMIT 1")

    def start_campaign(self, start: str, mode: str, workflow, commands_hash: str | None, now: str) -> dict:
        with self.transaction():
            if self.stopped():
                raise StateError("STOP is set")
            if self.active():
                raise StateError("An active campaign already owns this journal")
            if self.one("SELECT 1 FROM campaigns WHERE mode != ? LIMIT 1", (mode,)):
                raise StateError("Use different state directories for fixture and configured campaigns")
            from .config import Workflow
            for row in self.rows("SELECT DISTINCT workflow_hash,workflow_source FROM campaigns"):
                previous = Workflow.parse(row["workflow_source"])
                if previous.digest != row["workflow_hash"] or previous.delivery != workflow.delivery:
                    raise StateError("Use separate journals for private and public workflows; preserve the old journal")
                if previous.rehearsal_subject is not None or workflow.rehearsal_subject is not None:
                    raise StateError("Manual acceptance journals are single-use")
            if self.one("SELECT 1 FROM runs WHERE uncertain = 1 LIMIT 1"):
                raise StateError("Resolve uncertain earlier work before starting a new campaign")
            if self.one("SELECT 1 FROM campaigns WHERE start >= date(?, '-6 days') LIMIT 1", (start,)):
                raise StateError("Start date must be after the previous campaign's seven-day window")
            self.db.execute("INSERT INTO campaigns (id,start,days,mode,created_at,workflow_hash,workflow_source,commands_hash) VALUES (?,?,?,?,?,?,?,?)",
                            (uuid.uuid4().hex, start, 7, mode, now, workflow.digest, workflow.source, commands_hash))
        return self.active()

    def close_campaign(self, campaign_id: str, now: str) -> None:
        with self.transaction():
            self.db.execute("UPDATE campaigns SET ended_at=? WHERE id=? AND ended_at IS NULL", (now, campaign_id))

    def subject(self, campaign_id: str, slug: str, name: str, thesis: str) -> None:
        """Called in the same transaction as durable completion of the lock node."""
        changed = self.db.execute("UPDATE campaigns SET slug=?,name=?,thesis=? WHERE id=? AND slug IS NULL",
                                  (slug, name, thesis, campaign_id)).rowcount
        if changed != 1:
            raise StateError("The campaign already has a different subject")

    def lane_run(self, campaign: str, date: str, lane: str) -> dict | None:
        return self.one("SELECT * FROM runs WHERE campaign_id=? AND date=? AND lane=?", (campaign, date, lane))

    def run(self, run_id: str) -> dict | None:
        return self.one("SELECT * FROM runs WHERE id=?", (run_id,))

    def event(self, run_id: str, now: str, node: str | None, event_type: str, message: str) -> None:
        self.db.execute("INSERT INTO events (run_id,at,node,type,message) VALUES (?,?,?,?,?)",
                        (run_id, now, node, event_type, message))

    def enqueue(self, campaign: str, date: str, day: int, theme: str, lane: str, node: str, now: str) -> dict:
        with self.transaction():
            existing = self.lane_run(campaign, date, lane)
            if existing:
                return existing
            run_id = uuid.uuid4().hex
            self.db.execute("INSERT INTO runs (id,campaign_id,date,day,theme,lane,status,current_node,updated_at) VALUES (?,?,?,?,?,?,'queued',?,?)",
                            (run_id, campaign, date, day, theme, lane, node, now))
            self.event(run_id, now, node, "queued", "Time or upstream checkpoint reached")
            return self.run(run_id)

    def attempts(self, run_id: str) -> list[dict]:
        return self.rows("SELECT * FROM attempts WHERE run_id=? ORDER BY rowid", (run_id,))

    def next_number(self, run_id: str, node: str) -> int:
        return 1 + self.one("SELECT count(*) AS n FROM attempts WHERE run_id=? AND node=?", (run_id, node))["n"]

    def output(self, run_id: str, node: str) -> dict | None:
        a = self.one("SELECT invocation_id, attempt, output FROM attempts WHERE run_id=? AND node=? AND status='succeeded' ORDER BY attempt DESC LIMIT 1",
                     (run_id, node))
        if a:
            a["output"] = json.loads(a["output"])
        return a

    def attempt_dir(self, run_id: str, node: str, number: int) -> Path:
        return self.root / "work" / run_id / f"{node}-{number:02d}"

    def admit(self, run_id: str, node: str, number: int, now: str) -> str:
        invocation = hashlib.sha256(f"{run_id}:{node}:{number}".encode()).hexdigest()
        with self.transaction():
            if self.stopped():
                raise StateError("STOP is set")
            changed = self.db.execute("UPDATE runs SET status='running',started_at=COALESCE(started_at,?),updated_at=? WHERE id=? AND current_node=? AND status IN ('queued','running')",
                                      (now, now, run_id, node)).rowcount
            if changed != 1:
                raise StateError("Run is no longer actionable")
            self.db.execute("INSERT INTO attempts (run_id,node,attempt,invocation_id,status,started_at) VALUES (?,?,?,?,'running',?)",
                            (run_id, node, number, invocation, now))
            self.event(run_id, now, node, "started", f"Attempt {number}")
        return invocation

    def complete(self, run_id: str, node: str, attempt: int, now: str, next_node: str, output: dict,
                 summary: str, *, reason: str | None = None, subject: tuple | None = None) -> None:
        status = next_node[1:] if next_node.startswith("@") else "running"
        with self.transaction():
            changed = self.db.execute("UPDATE attempts SET status='succeeded',output=?,ended_at=?,summary=? WHERE run_id=? AND node=? AND attempt=? AND status='running'",
                                      (encode(output), now, summary, run_id, node, attempt)).rowcount
            if changed != 1:
                raise StateError("Attempt is no longer active")
            if subject:
                self.subject(*subject)
            current = None if status in {"succeeded", "awaiting_review"} else (node if status == "held" else next_node)
            ended = None if status == "running" else now
            self.db.execute("UPDATE runs SET current_node=?,status=?,reason=?,ended_at=?,updated_at=? WHERE id=?",
                            (current, status, reason, ended, now, run_id))
            self.event(run_id, now, node, "completed", summary)
            if ended:
                self.event(run_id, now, node, status, reason or ("Preview only; no upload" if status == "awaiting_review" else "Lane finished"))

    def hold(self, run_id: str, now: str, reason: str, uncertain: bool = False) -> None:
        with self.transaction():
            run = self.run(run_id)
            if run is None or run["status"] not in {"queued", "running"}:
                return
            self.db.execute("UPDATE attempts SET status='held',reason=?,ended_at=? WHERE run_id=? AND status='running'",
                            (reason, now, run_id))
            self.db.execute("UPDATE runs SET status='held',reason=?,uncertain=?,updated_at=?,ended_at=? WHERE id=?",
                            (reason, int(uncertain), now, now, run_id))
            self.event(run_id, now, run["current_node"], "held", reason)

    def recover_interrupted(self, campaign: dict, now: str) -> None:
        for row in self.rows("SELECT DISTINCT runs.id FROM runs JOIN attempts ON runs.id=attempts.run_id WHERE attempts.status='running' AND runs.campaign_id=?",
                             (campaign["id"],)):
            self.hold(row["id"], now, "INTERRUPTED_ATTEMPT · reconcile invocation before continuing", campaign["mode"] == "configured")

    def acknowledge(self, run_id: str, now: str, note: str) -> None:
        with self.transaction():
            run = self.run(run_id)
            if not run or not run["uncertain"]:
                raise StateError("No uncertain run with that id")
            self.db.execute("UPDATE runs SET uncertain=0,updated_at=? WHERE id=?", (now, run_id))
            # The private operator note never enters the dashboard. Record only its digest there.
            tag = hashlib.sha256(note.encode()).hexdigest()[:12]
            self.event(run_id, now, run["current_node"], "reconciled", f"Operator reconciled the effect externally ({tag}); no replay")
