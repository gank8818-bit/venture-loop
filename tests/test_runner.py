from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from venture_loop.artifacts import EvidenceError, make_ref, read_package, sha_json
from venture_loop.config import ConfigError, Workflow
from venture_loop.engine import Engine, date_at
from venture_loop.evidence import release_receipt, verified, video_id, video_receipt
from venture_loop.fixture import FixtureAdapter
from venture_loop.report import detail, status
from venture_loop.state import Busy, State, leader

PROJECT = Path(__file__).resolve().parent.parent
SOURCE = PROJECT / "workflow.toml"
BEGIN = date(2030, 1, 7)


class Spy(FixtureAdapter):
    def __init__(self, modify=None):
        self.calls = []
        self.modify = modify

    def execute(self, action, request, attempt_dir, stop_path):
        self.calls.append((action, request))
        result = super().execute(action, request, attempt_dir, stop_path)
        if self.modify:
            self.modify(action, request, result, attempt_dir)
        return result


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="venture-loop-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "state"
        self.workflow = Workflow.from_file(SOURCE)
        self.state = State(self.root, writable=True)
        self.addCleanup(self.state.__exit__, None, None, None)
        self.when = date_at(BEGIN - timedelta(days=1), "21:30", self.workflow)
        self.campaign = self.state.start_campaign(BEGIN.isoformat(), "fixture", self.workflow, None, self.when.isoformat())
        self.adapter = Spy()
        self.engine = Engine(self.state, self.campaign, self.workflow, self.adapter, lambda: self.when)

    def go(self, day, hhmm):
        self.when = date_at(BEGIN + timedelta(days=day - 1), hhmm, self.workflow)
        return self.engine.tick()

    def run_at(self, day, lane):
        return self.state.lane_run(self.campaign["id"], (BEGIN + timedelta(days=day - 1)).isoformat(), lane)

    def test_full_week_seals_seven_and_video_hold_does_not_block_creating(self):
        self.go(0, "21:30")
        for index in range(1, 8):
            self.go(index, "06:50")
            self.go(index, "07:20")
            self.go(index, "09:00")
            self.assertEqual(self.run_at(index, "creation")["status"], "succeeded")
            self.assertEqual(self.run_at(index, "release")["status"], "succeeded")
        self.assertEqual(self.run_at(3, "video")["reason"], "APP_WINDOW_RECORDER_UNAVAILABLE")
        self.assertEqual(self.run_at(4, "video")["status"], "awaiting_review")
        self.assertEqual(self.run_at(7, "video")["status"], "awaiting_review")
        expected = [(action, req["day"]) for action, req in self.adapter.calls if action in ("generate_shortlist", "repair")]
        self.assertEqual(expected, [("generate_shortlist", 1), ("repair", 2)])
        c = self.run_at(7, "creation")
        p = self.engine.output(c, "seal_package")
        manifest = read_package(self.engine.outbox, p, run=c, campaign=self.engine.campaign, mode="fixture")
        self.assertTrue(manifest["fixture"])
        self.assertEqual(set(manifest["steps"].values()), {False})
        self.assertEqual({p["path"] for p in manifest["notes"]}, {"notes/CHANGELOG.md", "notes/REVIEW.md", "notes/LESSONS.md"})
        self.assertEqual(next(req["context"]["video_format"] for action, req in self.adapter.calls if action == "render" and req["day"] == 7), "premiere")
        projected = status(self.root, self.workflow)
        self.assertEqual(len(projected["runs"]), 29)
        self.assertEqual({r["status"] for r in projected["runs"]} & {"posted"}, set())
        self.go(8, "00:00")
        self.assertIsNone(self.state.active())

    def test_status_reports_current_node_while_worker_is_active(self):
        seen = []
        def project(action, req, _result, _directory):
            if action == "verify":
                snapshot = status(self.root, self.workflow)
                run = next(item for item in snapshot["runs"] if item["id"] == req["run_id"])
                progress = detail(self.root, self.workflow, run["id"])
                seen.append((run["status"], run["current_node"], progress["attempts"][-1]["status"]))
        self.adapter.modify = project
        self.go(0, "21:30")
        self.go(1, "07:20")
        self.assertEqual(seen, [("running", "exec_verify", "running")])

    def test_duplicate_ticks_do_not_repeat_any_node(self):
        self.go(0, "21:30")
        self.go(1, "06:50")
        self.go(1, "07:19")
        self.assertIsNone(self.run_at(1, "creation"))
        self.go(1, "07:20")
        self.go(1, "08:59")
        self.assertIsNone(self.run_at(1, "video"))
        self.go(1, "09:00")
        n = len(self.adapter.calls)
        self.go(1, "09:00")
        self.go(1, "21:30")
        self.assertEqual(len(self.adapter.calls), n)
        self.assertEqual(self.state.one("SELECT count(*) AS n FROM runs")["n"], 5)

    def test_shortlist_not_backfilled_after_cutoff(self):
        self.go(1, "06:35")
        self.go(1, "09:00")
        self.assertIsNone(self.run_at(1, "shortlist"))
        self.assertTrue(self.run_at(1, "brief")["reason"].startswith("NO_VETTED_SHORTLIST"))
        self.assertTrue(self.run_at(1, "creation")["reason"].startswith("NO_DAILY_BRIEF"))
        self.assertIsNone(self.run_at(1, "release"))
        self.assertEqual(self.adapter.calls, [])

    def test_missed_calendar_day_does_not_borrow_prior_or_backfill(self):
        self.go(0, "21:30")
        self.go(1, "09:00")
        self.go(3, "09:00")
        self.assertIsNone(self.run_at(2, "creation"))
        self.assertTrue(self.run_at(3, "brief")["reason"].startswith("PREVIOUS_DAY_UNRESOLVED"))
        self.assertEqual(self.run_at(3, "video")["status"], "held")

    def test_exact_build_approval_does_not_match_prose_or_different_idea(self):
        def wrong(action, _req, result, _directory):
            if action == "approve":
                result["output"]["selected_idea"] += " but something else"
        self.adapter.modify = wrong
        self.go(0, "21:30")
        self.go(1, "09:00")
        self.assertTrue(self.run_at(1, "creation")["reason"].startswith("APPROVAL_SCOPE_MISMATCH"))
        self.assertNotIn("build", [a for a, _ in self.adapter.calls])

    def test_stop_and_modify_never_build(self):
        self.adapter.modify = lambda action, req, result, directory: result["output"].update(decision="MODIFY") if action == "approve" else None
        self.go(0, "21:30")
        self.go(1, "09:00")
        self.assertTrue(self.run_at(1, "creation")["reason"].startswith("APPROVAL_MODIFY"))
        self.assertNotIn("build", [a for a, _ in self.adapter.calls])

    def test_ambiguous_review_text_holds(self):
        self.adapter.modify = lambda action, req, result, directory: result["output"].update(verdict="REWORK\nDECISION: PASS") if action == "review" else None
        self.go(0, "21:30")
        self.go(1, "09:00")
        self.assertTrue(self.run_at(1, "creation")["reason"].startswith("REVIEW_INVALID"))
        self.assertIsNone(self.run_at(1, "release"))
        self.assertNotIn("repair", [a for a, _ in self.adapter.calls])

    def test_bad_scope_pass_repairs_at_most_ten_then_holds(self):
        self.adapter.modify = lambda action, req, result, directory: result["output"].update(scope_id="wrong") if action == "review" else None
        self.go(0, "21:30")
        self.go(1, "09:00")
        calls = [action for action, _ in self.adapter.calls]
        self.assertEqual(calls.count("repair"), 10)
        self.assertEqual(calls.count("verify"), 11)
        self.assertEqual(calls.count("review"), 11)
        self.assertTrue(self.run_at(1, "creation")["reason"].startswith("REPAIR_LIMIT"))
        self.assertIsNone(self.run_at(1, "release"))

    def test_valid_pass_on_last_recheck_can_seal(self):
        self.adapter.modify = lambda action, req, result, directory: result["output"].update(verdict="REWORK") if action == "review" and req["attempt"] <= 10 else None
        self.go(0, "21:30")
        self.go(1, "09:00")
        self.assertEqual([a for a, _ in self.adapter.calls].count("repair"), 10)
        self.assertEqual(self.run_at(1, "creation")["status"], "succeeded")

    def test_bad_installer_after_pass_is_not_packaged(self):
        def tamper(action, _req, _result, directory):
            if action == "finalize":
                (directory.parent / "exec_verify-01" / "fixture-installer.txt").write_text("different bytes", encoding="utf-8")
        self.adapter.modify = tamper
        self.go(0, "21:30")
        self.go(1, "09:00")
        self.assertTrue(self.run_at(1, "creation")["reason"].startswith("ARTIFACT_"))
        self.assertEqual(self.run_at(1, "creation")["current_node"], "exec_handoff")
        self.assertIsNone(self.run_at(1, "release"))

    def test_crash_after_intent_holds_without_replay(self):
        self.go(0, "21:30")
        self.go(1, "06:50")
        r = self.state.enqueue(self.campaign["id"], BEGIN.isoformat(), 1, self.workflow.themes[0]["label"], "creation", "exec_approval", self.when.isoformat())
        self.state.admit(r["id"], "exec_approval", 1, self.when.isoformat())
        self.go(1, "07:20")
        self.assertTrue(self.run_at(1, "creation")["reason"].startswith("INTERRUPTED_ATTEMPT"))
        self.assertNotIn("approve", [a for a, _ in self.adapter.calls])

    def test_stop_suppresses_later_work_and_leader_conflict(self):
        self.state.stop.touch()
        self.assertEqual(self.go(1, "09:00")["state"], "stopped")
        self.assertEqual(self.adapter.calls, [])
        with leader(self.root), self.assertRaises(Busy):
            with leader(self.root):
                self.fail("second worker got the lock")

    def test_historical_detail_uses_campaign_snapshot_not_edited_graph(self):
        self.go(0, "21:30")
        self.go(1, "07:20")
        changed = Workflow.parse(self.workflow.source.replace("Verify the exact installer", "Changed user label"))
        c = self.run_at(1, "creation")
        self.assertTrue(status(self.root, changed)["source_differs"])
        self.assertIn("Verify the exact installer", next(n["label"] for n in detail(self.root, changed, c["id"])["lane"]["nodes"] if n["id"] == "exec_verify"))


class BoundaryTests(unittest.TestCase):
    def test_bad_routes_and_changed_capability_rejected(self):
        baseline = Workflow.from_file(SOURCE).source
        for modified in (baseline.replace('next = "exec_review"', 'next = "unknown"'),
                         baseline.replace('max_visits = 10', 'max_visits = 11'),
                         baseline.replace('action = "build"\ncapability = "build"', 'action = "build"\ncapability = "inspect"')):
            with self.subTest(modified=modified[:20]), self.assertRaises(ConfigError):
                Workflow.parse(modified)

    def test_configured_mode_does_not_treat_extension_or_exit_zero_as_native_proof(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake = root / "test.dmg"
            fake.write_text("not an actual dmg", encoding="utf-8")
            with self.assertRaisesRegex(EvidenceError, "Intel/Apple Silicon"):
                verified({"accepted": True, "summary": "cross-compiled", "installer": make_ref(root, fake)}, root, "configured")
        package = {"id": "package", "manifest_sha256": "a" * 64}
        with self.assertRaisesRegex(EvidenceError, "confirmed readback"):
            release_receipt({"package_id": "package", "manifest_sha256": "a" * 64, "status": "started"}, package, "configured")

    def test_preview_cannot_be_claimed_from_an_upload_status_or_other_bytes(self):
        p = {"id": "release-id", "manifest_sha256": "e" * 64}
        run = {"day": 7, "date": "2030-01-13"}
        render = {"video": {"sha256": "a" * 64}, "cover": {"sha256": "b" * 64}}
        good = {"package_id": p["id"], "manifest_sha256": p["manifest_sha256"], "job_id": video_id(p, 7),
                "video_sha256": "a" * 64, "cover_sha256": "b" * 64, "platform": "youtube", "visibility": "private",
                "channel": "test", "copy_sha256": "c" * 64, "preview_receipt": "d" * 64, "submitted": False}
        video_receipt("preview", good, package=p, run=run, mode="configured", directory=Path("."), render=render)
        for change in ({"submitted": True}, {"posted_url": "https://example.invalid"}, {"cover_sha256": "a" * 64}):
            with self.subTest(change=change), self.assertRaises(EvidenceError):
                video_receipt("preview", {**good, **change}, package=p, run=run, mode="configured", directory=Path("."), render=render)

    def test_command_pin_blocks_new_mapping_and_simulated_configured_time(self):
        with tempfile.TemporaryDirectory(prefix="loop-pin-") as temp:
            path = Path(temp)
            commands = path / "commands.toml"
            commands.write_text("schema = 1\n[actions]\n", encoding="utf-8")
            base = [sys.executable, "-B", "-m", "venture_loop", "--state", str(path / "state"), "--commands", str(commands)]
            start = (date.today() + timedelta(days=2)).isoformat()
            enrollment = subprocess.run([*base, "start", "--mode", "configured", "--date", start], cwd=PROJECT, capture_output=True, text=True, check=True)
            self.assertFalse(json.loads(enrollment.stdout)["dispatched"])
            replay = subprocess.run([*base, "tick", "--at", "2030-01-07T09:00:00+08:00"], cwd=PROJECT, capture_output=True, text=True)
            self.assertEqual(replay.returncode, 2)
            self.assertIn("Cannot backdate", replay.stderr)
            commands.write_text("schema = 1\n[actions]\n# drift", encoding="utf-8")
            tick = subprocess.run([*base, "tick"], cwd=PROJECT, capture_output=True, text=True)
            self.assertEqual(tick.returncode, 2)
            self.assertIn("mapping drifted", tick.stderr)
            self.assertEqual(status(path / "state", Workflow.from_file(SOURCE))["runs"], [])


if __name__ == "__main__":
    unittest.main()
