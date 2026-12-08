from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from venture_loop import loops

PROJECT = Path(__file__).resolve().parents[1]
SIMPLE = '''\
schema = 1
objective = "Record the observation"
start = "check"
[[nodes]]
id = "check"
kind = "task"
instruction = "Read the local result."
routes = { ready = "@done", blocked = "@held" }
'''


class LoopsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="checkpoint-test-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "agent loops"
        self.journal = self.root / ".loops.sqlite3"

    def cmd(self, *args, rc=0, root=None):
        out, err = io.StringIO(), io.StringIO()
        root = self.root if root is None else root
        with redirect_stdout(out), redirect_stderr(err):
            actual = loops.main(["--root", str(root), *args])
        self.assertEqual(actual, rc, out.getvalue())
        self.assertEqual(err.getvalue(), "")
        payload = json.loads(out.getvalue())
        self.assertIs(payload["ok"], rc == 0)
        return payload

    def error(self, code, *args, rc=1, root=None):
        payload = self.cmd(*args, rc=rc, root=root)
        self.assertEqual(payload["error"]["code"], code)
        self.assertTrue(payload["error"]["message"])
        return payload

    def cli(self, *args, use_root=True, cwd=PROJECT):
        env = {**os.environ, "PYTHONPATH": str(PROJECT)}
        cmd = [sys.executable, "-B", "-m", "venture_loop.loops"]
        if use_root:
            cmd.extend(("--root", str(self.root)))
        return subprocess.run([*cmd, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=15)

    def define(self, slug, text=SIMPLE):
        self.root.mkdir(mode=0o700, exist_ok=True)
        path = self.root / f"{slug}.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def scheduled(self, slug, *, zone="America/New_York", daily="09:00", enabled="true"):
        setting = f"enabled = {enabled}\n" if enabled else ""
        schedule = f'[schedule]\n{setting}daily = "{daily}"\ntimezone = "{zone}"\n'
        return self.define(slug, SIMPLE.replace("[[nodes]]", f"{schedule}[[nodes]]"))

    def tick(self, iso, *args, rc=0):
        with patch.object(loops, "_utc_now", return_value=datetime.fromisoformat(iso)):
            return self.cmd("tick", *args, rc=rc)["loops"]

    def advance_args(self, slug, token, route, evidence="Observed the expected result.", *flags):
        return ("advance", slug, "--token", token, "--route", route, "--evidence", evidence, *flags)

    def step(self, slug, route, evidence="Observed the expected result.", *flags):
        token = self.cmd("next", slug)["token"]
        return self.cmd(*self.advance_args(slug, token, route, evidence, *flags))

    def test_scaffold_no_overwrite_or_implicit_run(self):
        self.assertEqual(self.cmd("list")["loops"], [])
        self.assertEqual(self.cmd("tick")["loops"], [])
        self.error("not_found", "status", "long-task")
        self.assertFalse(self.root.exists())
        objective = 'Verify “quotes”, \\paths and "escaping".\nThen document what worked.'
        first = self.cmd("new", "long-task", "--objective", objective)
        self.assertTrue(first["created"])
        path = self.root / "long-task.toml"
        updated = path.read_bytes() + b"# Manual edit must survive.\r\n"
        path.write_bytes(updated)
        same = self.cmd("ensure", "long-task", "--objective", objective, "--template", "recurring-review")
        self.assertFalse(same["created"])
        self.assertEqual(same["definition_hash"], hashlib.sha256(updated).hexdigest())
        self.error("conflict", "ensure", "long-task", "--objective", "A different objective")
        self.error("conflict", "new", "long-task", "--objective", objective)
        self.assertEqual(path.read_bytes(), updated)
        self.assertEqual(self.cmd("list")["loops"], ["long-task"])
        self.assertTrue(self.cmd("validate", "long-task")["valid"])
        graph = self.cmd("graph", "long-task")
        self.assertEqual((graph["objective"], graph["start"], graph["schedule"]), (objective, "plan", None))
        self.assertEqual(self.cmd("status", "long-task")["status"], "idle")
        self.error("no_active_run", "next", "long-task")
        self.assertEqual(self.cmd("history", "long-task")["events"], [])
        self.assertFalse(self.journal.exists())
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_independent_runs_and_stale_tokens_across_runs(self):
        for slug in ("beta", "alpha"):
            self.define(slug)
        one, two = self.cmd("start", "alpha"), self.cmd("start", "beta")
        self.assertNotEqual(one["run_id"], two["run_id"])
        self.assertEqual(self.cmd("list")["loops"], ["alpha", "beta"])
        self.assertEqual(self.cmd("next", "alpha")["token"], one["token"])
        self.assertFalse(self.cmd("start", "alpha")["created"])
        self.error("stale_token", *self.advance_args("alpha", two["token"], "ready"))
        final = self.cmd(*self.advance_args("alpha", one["token"], "ready"))
        self.assertEqual(final["status"], "done")
        self.assertIsNone(final["token"])
        self.assertEqual(self.cmd("status", "alpha")["run_id"], one["run_id"])
        self.error("no_active_run", "next", "alpha")
        self.error("stale_token", *self.advance_args("alpha", one["token"], "ready"))
        self.assertFalse(self.cmd("ensure", "alpha", "--objective", one["objective"])["created"])
        self.assertEqual(len(self.cmd("history", "alpha")["events"]), 2)
        self.assertEqual(self.cmd("next", "beta")["token"], two["token"])
        fresh = self.cmd("start", "alpha")
        self.assertNotEqual(fresh["run_id"], one["run_id"])
        self.assertEqual(fresh["visit"], 1)
        self.error("stale_token", *self.advance_args("alpha", one["token"], "ready"))
        old_events = self.cmd("history", "alpha", "--run", one["run_id"])["events"]
        self.assertEqual([e["event"] for e in old_events], ["started", "advanced"])
        self.error("not_found", "history", "alpha", "--run", two["run_id"])
        self.assertEqual(stat.S_IMODE(self.journal.stat().st_mode), 0o600)

    def test_run_uses_exact_pinned_definition_even_when_source_changes(self):
        original = SIMPLE.replace("\n", "\r\n") + "# Pinned comment\r\n"
        path = self.define("edit", original)
        first = self.cmd("start", "edit")
        self.assertEqual(first["definition_hash"], hashlib.sha256(original.encode()).hexdigest())
        replacement = SIMPLE.replace("Record the observation", "A changed objective").replace(
            "Read the local result.", "Read the changed result.").replace('ready = "@done"', 'pass = "@done"')
        path.write_text(replacement, encoding="utf-8")
        self.assertNotEqual(self.cmd("graph", "edit")["definition_hash"], first["definition_hash"])
        self.assertEqual(self.cmd("next", "edit")["objective"], first["objective"])
        path.write_bytes(b"not even TOML\xff")
        self.error("invalid_definition", "validate", "edit")
        self.assertEqual(self.cmd("start", "edit")["token"], first["token"])
        self.assertEqual(self.cmd("status", "edit")["instruction"], first["instruction"])
        self.error("invalid_route", *self.advance_args("edit", first["token"], "pass"))
        self.assertEqual(self.cmd(*self.advance_args("edit", first["token"], "ready"))["status"], "done")
        path.write_text(replacement, encoding="utf-8")
        second = self.cmd("start", "edit")
        self.assertEqual((second["objective"], second["instruction"]), ("A changed objective", "Read the changed result."))
        self.assertIn("pass", second["routes"])
        path.unlink()
        self.assertEqual(self.cmd("next", "edit")["token"], second["token"])
        self.assertEqual(self.step("edit", "pass")["status"], "done")
        self.assertEqual(len(self.cmd("history", "edit")["events"]), 4)

    def test_schedule_opt_in_local_day_dedup_no_backfill_and_holds(self):
        self.cmd("ensure", "template", "--template", "recurring-review", "--objective", "Review progress")
        path = self.scheduled("daily", enabled="")
        self.assertFalse(self.cmd("graph", "template")["schedule"]["enabled"])
        disabled = self.tick("2030-01-07T14:20:00Z")
        self.assertEqual([(item["slug"], item["result"]) for item in disabled],
                         [("daily", "disabled"), ("template", "disabled")])
        self.assertFalse(self.journal.exists())
        self.scheduled("daily")
        self.assertEqual(self.tick("2030-01-07T13:59:59Z", "daily")[0]["result"], "not_due")
        self.assertFalse(self.journal.exists())
        self.assertEqual(self.cmd("status", "daily")["status"], "idle")
        first = self.tick("2030-01-07T14:00:00Z", "daily")[0]
        self.assertEqual((first["scheduled_date"], first["result"], first["node"]), ("2030-01-07", "admitted", "check"))
        self.assertEqual(first["trigger"], "scheduled")
        self.assertEqual(self.tick("2030-01-07T15:00:00Z", "daily")[0]["run_id"], first["run_id"])
        self.assertEqual(self.tick("2030-01-08T15:00:00Z", "daily")[0]["result"], "active")
        self.assertEqual(self.step("daily", "ready")["status"], "done")
        self.assertEqual(self.tick("2030-01-07T23:59:59Z", "daily")[0]["result"], "already_admitted")
        second = self.tick("2030-01-11T01:00:00Z", "daily")[0]
        self.assertEqual((second["scheduled_date"], second["result"]), ("2030-01-10", "admitted"))
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(self.step("daily", "blocked")["status"], "held")
        held = self.tick("2030-01-11T14:01:00Z", "daily")[0]
        self.assertEqual((held["result"], held["run_id"]), ("held", second["run_id"]))
        self.assertFalse(self.cmd("ensure", "daily", "--objective", first["objective"])["created"])
        self.assertEqual(self.cmd("status", "daily")["status"], "held")
        manual = self.cmd("start", "daily")
        self.assertEqual(manual["trigger"], "manual")
        self.assertIsNone(manual["scheduled_date"])
        self.assertEqual(self.tick("2030-01-11T14:02:00Z", "daily")[0]["result"], "active")
        self.step("daily", "ready")
        third = self.tick("2030-01-11T14:03:00Z", "daily")[0]
        self.assertEqual(third["scheduled_date"], "2030-01-11")
        starts = [e for e in self.cmd("history", "daily")["events"] if e["event"] == "started"]
        self.assertEqual([e["scheduled_date"] for e in starts], ["2030-01-07", "2030-01-10", None, "2030-01-11"])
        self.assertTrue(path.exists())

    def test_schedule_dst_missing_and_repeated_wall_times(self):
        self.scheduled("spring", daily="02:30")
        self.scheduled("fall", daily="01:30")
        self.assertEqual(self.tick("2024-03-10T14:00:00Z", "spring")[0]["result"], "nonexistent_time")
        self.assertFalse(self.journal.exists())
        self.assertEqual(self.tick("2024-11-03T05:29:00Z", "fall")[0]["result"], "not_due")
        first = self.tick("2024-11-03T05:30:00Z", "fall")[0]
        self.assertEqual(first["result"], "admitted")
        self.step("fall", "ready")
        repeat = self.tick("2024-11-03T06:30:00Z", "fall")[0]
        self.assertEqual((repeat["result"], repeat["run_id"]), ("already_admitted", first["run_id"]))

    def test_tick_all_reports_errors_without_blocking_independent_loops(self):
        self.define("broken", "bad = true\n")
        self.scheduled("good", zone="Etc/UTC")
        report = self.tick("2030-01-07T10:00:00Z", rc=1)
        self.assertEqual(report[0]["error"]["code"], "invalid_definition")
        self.assertEqual(report[1]["result"], "admitted")

    def test_review_fresh_visits_human_assertion_and_evidence(self):
        self.cmd("new", "proposal", "--objective", "Verify a proposal")
        initial = self.cmd("start", "proposal")
        self.assertEqual((initial["node"], initial["kind"]), ("plan", "task"))
        self.error("invalid_evidence", *self.advance_args("proposal", initial["token"], "ready", "x" * 501))
        self.error("invalid_evidence", *self.advance_args("proposal", initial["token"], "ready", "\n\t\x1b"))
        self.error("unexpected_approval", *self.advance_args("proposal", initial["token"], "ready", "Observed", "--human-approved"))
        self.assertEqual(self.step("proposal", "ready", " \tMilestone\n\x1b test \u202e passed.  ")["node"], "work")
        review = self.step("proposal", "ready")
        self.assertEqual((review["kind"], review["visit"]), ("review", 1))
        self.assertEqual(self.step("proposal", "revise")["node"], "revise")
        fresh = self.step("proposal", "ready")
        self.assertEqual((fresh["node"], fresh["visit"], fresh["run_id"]), ("review", 2, review["run_id"]))
        self.error("stale_token", *self.advance_args("proposal", review["token"], "pass"))
        gate = self.step("proposal", "pass")
        self.assertEqual(gate["kind"], "approval")
        self.error("approval_required", *self.advance_args("proposal", gate["token"], "approved"))
        self.assertEqual(self.cmd("next", "proposal")["token"], gate["token"])
        final = self.step("proposal", "approved", "Operator approved the reviewed result.", "--human-approved")
        self.assertEqual(final["status"], "done")
        events = self.cmd("history", "proposal")["events"]
        self.assertEqual([event["target"] for event in events], ["plan", "work", "review", "revise", "review", "approval", "@done"])
        self.assertEqual(events[1]["evidence"], "Milestone test passed.")
        self.assertIs(events[-1]["human_approved"], True)
        page = self.cmd("history", "proposal", "--limit", "2")
        self.assertEqual(page["events"], events[-2:])
        earlier = self.cmd("history", "proposal", "--before", str(page["next_before"]))
        self.assertEqual(earlier["events"], events[:-2])
        self.assertIsNone(earlier["next_before"])

    def test_visit_limit_holds_without_entering_exhausted_node(self):
        self.cmd("new", "repeat", "--objective", "Review repeatedly", "--template", "recurring-review")
        self.cmd("start", "repeat")
        self.step("repeat", "ready")
        for visit in (1, 2):
            self.assertEqual(self.step("repeat", "revise")["visit"], visit)
            self.assertEqual(self.step("repeat", "ready")["visit"], visit + 1)
        last = self.step("repeat", "revise", "Third revision was necessary.")
        self.assertEqual((last["status"], last["reason"], last["node"]), ("held", "visit_limit", None))
        event = self.cmd("history", "repeat")["events"][-1]
        self.assertEqual((event["node"], event["destination"], event["target"]), ("review", "revise", "@held"))
        self.assertEqual(event["evidence"], "Third revision was necessary.")
        self.error("no_active_run", "next", "repeat")

    def test_strict_validation_rejects_bad_edges_and_unexitable_cycles(self):
        extra = '\n[[nodes]]\nid = "other"\nkind = "review"\ninstruction = "Review."\nroutes = { ready = "@done" }\n'
        cases = {
            "missing": (SIMPLE.replace('ready = "@done"', 'ready = "absent"'), "unknown route destination"),
            "unreachable": (SIMPLE + extra, "Unreachable"),
            "cycle": (SIMPLE.replace('ready = "@done", blocked = "@held"', 'ready = "check"'), "No path"),
            "trapped": (SIMPLE.replace('ready = "@done"', 'ready = "other"')
                        + extra.replace('ready = "@done"', 'ready = "other"'), "No path"),
            "cap": (SIMPLE + "max_visits = 17\n", "max_visits"),
            "boolean-cap": (SIMPLE + "max_visits = true\n", "max_visits"),
            "approval": (SIMPLE.replace('kind = "task"', 'kind = "approval"'), "approved route"),
            "command": (SIMPLE + 'command = "not data"\n', "unknown command"),
            "clock": (SIMPLE.replace("[[nodes]]", '[schedule]\ndaily = "9:00"\ntimezone = "Etc/UTC"\n[[nodes]]'), "HH:MM"),
            "zone": (SIMPLE.replace("[[nodes]]", '[schedule]\ndaily = "09:00"\ntimezone = "../UTC"\n[[nodes]]'), "IANA zone"),
        }
        for slug, (text, message) in cases.items():
            with self.subTest(slug=slug):
                self.define(slug, text)
                self.assertIn(message, self.error("invalid_definition", "validate", slug)["error"]["message"])
                self.error("invalid_definition", "start", slug)
        self.assertFalse(self.journal.exists())
        self.define("bounded", SIMPLE.replace('ready = "@done"', 'again = "check", ready = "@done"'))
        self.assertEqual(self.cmd("graph", "bounded")["nodes"][0]["max_visits"], 1)
        self.cmd("start", "bounded")
        self.assertEqual(self.step("bounded", "again")["reason"], "visit_limit")

    def test_unsafe_paths_are_refused(self):
        target = self.base / "elsewhere"
        target.mkdir(mode=0o700)
        aliases = self.base / "alias"
        aliases.symlink_to(target, target_is_directory=True)
        self.error("unsafe_path", "ensure", "one", "--objective", "Don't write", root=aliases)
        self.error("unsafe_path", "ensure", "one", "--objective", "Don't write", root=aliases / "nested")
        self.error("unsafe_path", "list", root=self.base / "sub" / ".." / "elsewhere")
        self.assertEqual(list(target.iterdir()), [])
        self.error("invalid_slug", "ensure", "../escape", "--objective", "Don't write")
        self.error("invalid_slug", "ensure", "UPPER", "--objective", "Don't write")
        self.assertFalse(self.root.exists())
        definition = self.define("valid")
        linked = self.root / "linked.toml"
        linked.symlink_to(definition)
        self.error("unsafe_path", "start", "linked")
        self.error("unsafe_path", "ensure", "linked", "--objective", "Don't write")
        self.assertEqual(self.cmd("list")["loops"], ["valid"])
        self.journal.symlink_to(target / "fake-journal")
        self.error("unsafe_path", "status", "valid")
        self.error("unsafe_path", "start", "valid")
        self.assertFalse((target / "fake-journal").exists())
        self.journal.unlink()
        self.cmd("start", "valid")
        sidecar = self.journal.with_name(self.journal.name + "-journal")
        sidecar.symlink_to(target / "fake-sidecar")
        self.error("unsafe_path", "next", "valid")
        self.assertFalse((target / "fake-sidecar").exists())

    def test_does_not_use_campaign_journal_or_execute_instructions(self):
        marker = self.base / "should-not-exist"
        command = f"touch {marker}"
        self.define("inert", SIMPLE.replace("Read the local result.", command))
        campaign = self.root / "journal.sqlite3"
        campaign.write_bytes(b"Not a checkpoint journal")
        outbox = self.root / "outbox"
        outbox.mkdir()
        active = self.cmd("start", "inert")
        self.assertEqual(active["instruction"], command)
        self.step("inert", "ready")
        self.assertFalse(marker.exists())
        self.assertEqual(campaign.read_bytes(), b"Not a checkpoint journal")
        self.assertEqual(list(outbox.iterdir()), [])

    def test_foreign_sqlite_format_cannot_be_initialized_as_a_loop_journal(self):
        self.define("valid")
        with closing(sqlite3.connect(self.journal)) as db:
            db.execute("CREATE TABLE foreign_state (value TEXT)")
            db.execute("INSERT INTO foreign_state VALUES ('keep')")
            db.commit()
        self.journal.chmod(0o600)
        before = self.journal.read_bytes()
        self.error("journal_format", "start", "valid")
        self.assertEqual(self.journal.read_bytes(), before)

    def test_concurrent_ensure_start_and_compare_and_swap(self):
        def launch(*args):
            proc = self.cli(*args)
            return proc.returncode, json.loads(proc.stdout), proc.stderr

        def race(*args):
            with ThreadPoolExecutor(max_workers=4) as pool:
                jobs = [pool.submit(launch, *args) for _ in range(4)]
                return [job.result(timeout=20) for job in jobs]

        ensures = race("ensure", "race", "--objective", "Compare writers")
        self.assertTrue(all(rc == 0 and not err for rc, _, err in ensures), ensures)
        self.assertEqual(sum(data["created"] for _, data, _ in ensures), 1)
        self.assertFalse(self.journal.exists())
        starts = race("start", "race")
        self.assertTrue(all(rc == 0 and not err for rc, _, err in starts), starts)
        self.assertEqual(sum(data["created"] for _, data, _ in starts), 1)
        tokens = {data["token"] for _, data, _ in starts}
        self.assertEqual(len(tokens), 1)
        advances = race(*self.advance_args("race", tokens.pop(), "ready"))
        self.assertEqual(sorted(rc for rc, _, _ in advances), [0, 1, 1, 1], advances)
        self.assertTrue(all(data["error"]["code"] == "stale_token" and not err for rc, data, err in advances if rc))
        self.assertEqual(self.cmd("status", "race")["node"], "work")
        self.assertEqual(len(self.cmd("history", "race")["events"]), 2)

    def test_module_cli_default_root_json_usage_and_no_fake_clock(self):
        proc = self.cli("ensure", "standalone", "--objective", "Check CLI", use_root=False, cwd=self.base)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertTrue(json.loads(proc.stdout)["created"])
        self.assertTrue((self.base / ".agent-loops" / "standalone.toml").is_file())
        self.assertFalse((self.base / ".agent-loops" / ".loops.sqlite3").exists())
        help_data = self.cmd("--help")
        self.assertIn("--root", help_data["help"])
        self.assertIn("operator assertion", self.cmd("advance", "--help")["help"])
        self.error("usage", "tick", "--at", "2030-01-07T14:00:00Z", rc=2)
        self.error("usage", "history", "one", "latest", rc=2)
        self.error("usage", "new", "missing", rc=2)
        proc = self.cli("next", "standalone", use_root=False, cwd=self.base)
        self.assertEqual((proc.returncode, proc.stderr), (1, ""))
        self.assertEqual(json.loads(proc.stdout)["error"]["code"], "no_active_run")


if __name__ == "__main__":
    unittest.main()
