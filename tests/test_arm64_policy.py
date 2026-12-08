"""Offline policy regression fixtures; the native hardware rehearsal is separate."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from acceptance.artifact_check import CheckFailed, deployment_target
from venture_loop.artifacts import EvidenceError, make_ref, read_package, sha_json
from venture_loop.config import ConfigError, Workflow
from venture_loop.engine import Engine, date_at
from venture_loop.evidence import verified
from venture_loop.fixture import FixtureAdapter
from venture_loop.report import pinned
from venture_loop.state import State, StateError

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT.joinpath("workflow.toml").read_text(encoding="utf-8")
LEGACY_BASE = "".join(line for line in BASE.splitlines(keepends=True) if not line.startswith("minimum_macos = "))
PROFILE = ROOT.joinpath("acceptance/m5-profile.toml").read_text(encoding="utf-8")


def fake_verification(directory):
    installer = directory / "simulated-private.zip"
    installer.write_bytes(b"synthetic policy fixture, not an app archive\n")
    return {"accepted": True, "summary": "Synthetic runtime receipt for unit test", "installer": make_ref(directory, installer),
            "strict_signature": True, "tests_receipt": "a" * 64, "signing_receipt": "b" * 64, "resources_receipt": "c" * 64,
            "runtime_targets": [{"arch": "arm64", "minimum_macos": "14.0", "launched": True,
                                 "runtime_kind": "headless_self_test", "receipt": "d" * 64}]}


class PolicyTests(unittest.TestCase):
    def test_workflow_parses_an_optional_exact_deployment_target(self):
        self.assertEqual(Workflow.parse(BASE).minimum_macos, "15.0")
        self.assertIsNone(Workflow.parse(LEGACY_BASE).minimum_macos)
        self.assertEqual(Workflow.parse(BASE.replace('"15.0"', '"15.0.0"')).minimum_macos, "15.0")
        self.assertEqual(Workflow.parse(BASE.replace('"15.0"', '"15.0.1"')).minimum_macos, "15.0.1")
        for invalid in ('15.0', '"15"', '"15.0+"', '"15.0.0.0"', '" 15.0"'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ConfigError, "studio.minimum_macos"):
                Workflow.parse(BASE.replace('"15.0"', invalid))

    def test_deployment_readback_normalizes_plist_and_mach_o_both_ways(self):
        for plist, mach in (("15.0", "15.0.0"), ("15.0.0", "15.0")):
            with self.subTest(plist=plist, mach=mach):
                checked = deployment_target({"LSMinimumSystemVersion": plist}, f"   platform MACOS\n      minos {mach}\n", "15.0")
                self.assertEqual(checked, {"minimum_macos": "15.0", "plist_minimum_macos": plist, "mach_o_minimum_macos": mach})
        for plist, mach, platform in (("15.0", "15.0.1", "MACOS"), ("26.0", "26.0", "MACOS"), ("15.0", "15.0", "IOS")):
            with self.subTest(plist=plist, mach=mach, platform=platform), self.assertRaises(CheckFailed):
                deployment_target({"LSMinimumSystemVersion": plist}, f"   platform {platform}\n      minos {mach}\n", "15.0")

    def test_pinned_minimum_requires_exact_version_and_installer(self):
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            output = fake_verification(directory)
            target = output["runtime_targets"][0]
            sha = output["installer"]["sha256"]
            target["installer_sha256"] = sha
            for match in ("15.0", "15.0.0"):
                with self.subTest(minimum_macos=match):
                    target["minimum_macos"] = match
                    verified(output, directory, "configured", ("arm64",), private=True, minimum_macos="15.0")
            for mismatch in ("26.0", "14.0", "15.0.1", 15.0, None):
                with self.subTest(minimum_macos=mismatch), self.assertRaisesRegex(EvidenceError, "pinned macOS 15.0"):
                    target["minimum_macos"] = mismatch
                    verified(output, directory, "configured", ("arm64",), private=True, minimum_macos="15.0")
            target.update(minimum_macos="15.0", installer_sha256="9" * 64)
            with self.assertRaisesRegex(EvidenceError, "Exact installer"):
                verified(output, directory, "configured", ("arm64",), private=True, minimum_macos="15.0")
            del target["installer_sha256"]
            with self.assertRaisesRegex(EvidenceError, "Exact installer"):
                verified(output, directory, "configured", ("arm64",), private=True, minimum_macos="15.0")

    def test_explicit_private_target_has_no_public_seed(self):
        private = Workflow.parse(BASE + "\n" + PROFILE)
        self.assertEqual(private.architectures, ("arm64",))
        self.assertEqual(private.delivery, "private")
        self.assertEqual(Workflow.parse(BASE).architectures, ("arm64", "x86_64"))
        for invalid in (PROFILE.replace('delivery = "private"', 'delivery = "public"'),
                        PROFILE.replace('["arm64"]', '["arm64", "arm64"]'),
                        PROFILE.replace('["arm64"]', '["M5"]')):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigError):
                Workflow.parse(BASE + "\n" + invalid)

    def test_public_boundaries_reject_private_archive_and_proof(self):
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            output = fake_verification(directory)
            verified(output, directory, "configured", ("arm64",), private=True)
            with self.assertRaises(EvidenceError):
                verified(output, directory, "configured", ("arm64",), private=False)
            without_private_zip = directory / "same-fixture.dmg"
            without_private_zip.write_bytes(b"Not a dmg; checking verifier rule, not artifact decoding")
            output["installer"] = make_ref(directory, without_private_zip)
            with self.assertRaisesRegex(EvidenceError, "arm64 runtime evidence"):
                verified(output, directory, "configured", ("arm64",), private=False)
            output.update(signing_kind="developer_id", notarization_receipt="f" * 64)
            target = output["runtime_targets"][0]
            target.pop("runtime_kind")
            with self.assertRaises(EvidenceError):
                verified(output, directory, "configured", ("arm64",), private=False)
            target.update(runtime_kind="installed_gui", installer_sha256=output["installer"]["sha256"])
            verified(output, directory, "configured", ("arm64",), private=False)

    def test_manual_rehearsal_state_cannot_be_scheduled_or_reused_by_public_work(self):
        private = Workflow.parse(BASE + "\n" + PROFILE)
        stamp = date_at(date(2030, 1, 7), "13:20", private)
        with tempfile.TemporaryDirectory() as scratch, State(Path(scratch).resolve() / "run", writable=True) as state:
            c = state.start_campaign(stamp.date().isoformat(), "configured", private, sha_json("test"), stamp.isoformat())
            with self.assertRaisesRegex(StateError, "cannot be scheduled"):
                Engine(state, c, private, FixtureAdapter(), lambda: stamp).tick()
            state.close_campaign(c["id"], stamp.isoformat())
            later = stamp + timedelta(days=9)
            with self.assertRaisesRegex(StateError, "separate journals"):
                state.start_campaign(later.date().isoformat(), "configured", Workflow.parse(BASE), sha_json("test"), later.isoformat())

    def test_private_real_mode_routes_to_capture_without_external_release_dispatch(self):
        self.check_private_route(BASE)

    def test_legacy_pinned_workflow_still_admits_its_original_receipts(self):
        self.check_private_route(LEGACY_BASE)

    def test_configured_minimum_mismatch_holds_before_review(self):
        for mismatch in ("14.0", "26.0"):
            with self.subTest(minimum_macos=mismatch):
                self.check_private_route(BASE, mismatch=mismatch)

    def check_private_route(self, base, *, mismatch=None):
        workflow = Workflow.parse(base + "\n" + PROFILE)
        expected_minimum = workflow.minimum_macos
        self.assertEqual(workflow.delivery, "private")
        stamp = date_at(date(2030, 1, 7), "13:20", workflow)
        calls = []
        self_case = self

        class Adapter(FixtureAdapter):
            def execute(self, action, request, attempt_dir, stop_path):
                calls.append(action)
                if action in {"generate_shortlist", "publish_release", "publish_site", "collect_feedback", "preview"}:
                    raise AssertionError("Would dispatch a private builtin to a worker")
                if expected_minimum is None:
                    self_case.assertNotIn("minimum_macos", request["context"])
                else:
                    self_case.assertEqual(request["context"]["minimum_macos"], expected_minimum)
                if action == "verify":
                    output = fake_verification(attempt_dir)
                    if expected_minimum is not None:
                        output["runtime_targets"][0].update(minimum_macos=mismatch or "15.0.0",
                                                            installer_sha256=output["installer"]["sha256"])
                    return {"status": "ok", "output": output}
                if action == "capture":
                    self.installer_sha = request["context"]["installer_sha256"]
                    return {"status": "hold", "reason": "APP_WINDOW_RECORDER_UNAVAILABLE", "output": {}}
                return super().execute(action, request, attempt_dir, stop_path)

        adapter = Adapter()
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve() / "private"
            with State(root, writable=True) as state:
                campaign = state.start_campaign(stamp.date().isoformat(), "configured", workflow, sha_json("test"), stamp.isoformat())
                saved = pinned(campaign, Workflow.parse(BASE + "\n" + PROFILE))
                self.assertEqual(saved.source, workflow.source)
                engine = Engine(state, campaign, saved, adapter, lambda: stamp)
                lanes = engine.rehearse_first_day()
                if mismatch is not None:
                    self.assertEqual([r["status"] for r in lanes], ["succeeded", "succeeded", "held"])
                    self.assertIn("MINIMUM_MACOS_MISMATCH", lanes[-1]["reason"])
                    self.assertNotIn("review", calls)
                    self.assertFalse(engine.outbox.exists())
                    return
                self.assertEqual([r["status"] for r in lanes], ["succeeded", "succeeded", "succeeded", "succeeded", "held"])
                self.assertEqual(lanes[-1]["reason"], "APP_WINDOW_RECORDER_UNAVAILABLE")
                self.assertNotIn("render", calls)
                pin = engine.output(lanes[2], "seal_package")
                manifest = read_package(engine.outbox, pin, run=lanes[2], campaign=engine._package_campaign(), mode="configured")
                self.assertTrue(manifest["private_rehearsal"])
                self.assertEqual(manifest["contract"], "venture-private-release/1")
                self.assertFalse(any(manifest["steps"].values()))
                self.assertEqual(manifest["files"][0]["sha256"], adapter.installer_sha)
                with self.assertRaises(EvidenceError):
                    read_package(engine.outbox, pin, run=lanes[2], campaign=engine.campaign, mode="configured")
                with self.assertRaisesRegex(EvidenceError, "fresh private journal"):
                    engine.rehearse_first_day()


if __name__ == "__main__":
    unittest.main()
