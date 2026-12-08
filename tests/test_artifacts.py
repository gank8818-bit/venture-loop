"""Offline tests. A .dmg test name does not imply a real or signed installer."""
import copy
import hashlib
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from venture_loop import artifacts
from venture_loop.artifacts import EvidenceError, file_ref, make_ref, read_package, seal_package, sha_json


class ArtifactTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="venture-loop-artifacts-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.verification_dir = self.root / "verification"
        (self.verification_dir / "output").mkdir(parents=True)
        self.outbox = self.root / "unwatched-outbox"

    def inputs(self, mode="fixture", day=1):
        start = date(2026, 12, 1)
        when = (start + timedelta(days=day - 1)).isoformat()
        run = {"id": "0123456789ab-run-a", "date": when, "day": day, "theme": "Refinement", "campaign_id": "week-a"}
        campaign = {"id": "week-a", "slug": "field-cards", "name": "Field Cards 索引", "thesis": "Local index",
                    "start": start.isoformat(), "days": 7, "mode": mode}
        name = "Field Cards.txt" if mode == "fixture" else "Field Cards.dmg"
        source = self.verification_dir / "output" / name
        source.write_bytes(b"Synthetic install input for hash tests only.\n")
        scope = {"id": "a" * 64, "run_id": run["id"], "date": when, "slug": campaign["slug"]}
        verification = {"invocation_id": "b" * 64, "accepted": True,
                        "installer": make_ref(self.verification_dir, source)}
        review = {"verdict": "PASS", "scope_id": scope["id"], "verification_id": verification["invocation_id"],
                  "installer_sha256": verification["installer"]["sha256"], "review_receipt": "c" * 64,
                  "summary": "Synthetic PASS bound to exact bytes"}
        final = {"summary": "Résumé of the work", "changelog": f"## Day {day} of 7\n\nExact changes.\n"}
        if day == 7:
            final.update(review="Product review\n", lessons="Lessons learned\n", promo_brief="Optional creative brief\n")
        return dict(run=run, campaign=campaign, scope=scope, verification=verification,
                    verification_dir=self.verification_dir, review=review, final=final,
                    mode=mode, now=f"{when}T11:00:00+08:00")

    def read(self, pin, args):
        return read_package(self.outbox, pin, **{k: args[k] for k in ("run", "campaign", "mode")})

    def write_new_pin(self, pin, manifest):
        path = self.outbox / pin["id"] / "release.json"
        raw = json.dumps(manifest, ensure_ascii=False, allow_nan=False).encode("utf-8")
        path.write_bytes(raw)
        return {**pin, "manifest_sha256": hashlib.sha256(raw).hexdigest()}

    def test_canonical_json(self):
        canonical = '{"a":[true,3],"z":"雪"}'.encode("utf-8")
        self.assertEqual(sha_json({"z": "雪", "a": [True, 3]}), hashlib.sha256(canonical).hexdigest())
        self.assertEqual(sha_json({"a": [True, 3], "z": "雪"}), hashlib.sha256(canonical).hexdigest())
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                sha_json({"value": value})
        error = EvidenceError("TEST", "readable message")
        self.assertEqual((error.code, error.message, str(error)), ("TEST", "readable message", "readable message"))

    def test_nested_reference_and_tampering(self):
        file = self.verification_dir / "output" / "café.txt"
        file.write_bytes(b"exact bytes")
        ref = make_ref(self.verification_dir, file)
        self.assertEqual(ref, {"path": "output/café.txt", "bytes": 11,
                               "sha256": hashlib.sha256(b"exact bytes").hexdigest()})
        self.assertEqual(file_ref(self.verification_dir, ref, extensions=(".txt",)), file)
        with self.assertRaises(EvidenceError):
            file_ref(self.verification_dir, ref, extensions=(".dmg",))
        file.write_bytes(b"other bytes")
        with self.assertRaises(EvidenceError) as raised:
            file_ref(self.verification_dir, ref)
        self.assertEqual(raised.exception.code, "ARTIFACT_HASH")
        file.write_bytes(b"short")
        with self.assertRaises(EvidenceError) as raised:
            file_ref(self.verification_dir, ref)
        self.assertEqual(raised.exception.code, "ARTIFACT_SIZE")

    def test_invalid_ref_shape_and_paths(self):
        ref = self.inputs()["verification"]["installer"]
        invalid = [None, [], {"path": ref["path"]}, {**ref, "extra": 0},
                   {**ref, "sha256": ref["sha256"].upper()}, {**ref, "sha256": "0" * 63}]
        invalid.extend({**ref, "bytes": n} for n in (True, 2.0, "2", 0, -1, 2 * 1024**3 + 1))
        invalid.extend({**ref, "path": path} for path in (
            None, "", str(self.verification_dir / ref["path"]), "../outside.txt", "output/../output/Field Cards.txt",
            "./output/Field Cards.txt", "output//Field Cards.txt", "output/Field Cards.txt/",
            "output\\Field Cards.txt", "C:/work/Field Cards.txt", "bad\x00.txt"))
        for bad in invalid:
            with self.subTest(ref=bad), self.assertRaises(EvidenceError):
                file_ref(self.verification_dir, bad)
        outside = self.root / "outside.txt"
        outside.write_bytes(b"some bytes")
        for bad in (outside, self.verification_dir, self.verification_dir / "output" / ".." / ref["path"]):
            with self.subTest(path=bad), self.assertRaises(EvidenceError):
                make_ref(self.verification_dir, bad)

    def test_leaf_and_parent_symlinks_including_internal_links(self):
        ref = self.inputs()["verification"]["installer"]
        file = self.verification_dir / ref["path"]
        leaf = self.verification_dir / "alias.txt"
        leaf.symlink_to(file)
        parent = self.verification_dir / "alias"
        parent.symlink_to(file.parent, target_is_directory=True)
        for path in (leaf, parent / file.name):
            with self.subTest(path=path):
                with self.assertRaises(EvidenceError):
                    file_ref(self.verification_dir, {**ref, "path": path.relative_to(self.verification_dir).as_posix()})
                with self.assertRaises(EvidenceError):
                    make_ref(self.verification_dir, path)

    def test_reject_nonregular_empty_and_actual_oversize(self):
        ref = self.inputs()["verification"]["installer"]
        empty = self.verification_dir / "empty.txt"
        empty.touch()
        fifo = self.verification_dir / "pipe.txt"
        os.mkfifo(fifo)
        large = self.verification_dir / "large.txt"
        with large.open("wb") as file:
            file.truncate(2 * 1024**3 + 1)
        for path in (empty, fifo, large, self.verification_dir / "output"):
            with self.subTest(path=path):
                with self.assertRaises(EvidenceError):
                    file_ref(self.verification_dir, {**ref, "path": path.name})
                with self.assertRaises(EvidenceError):
                    make_ref(self.verification_dir, path)

    def test_detects_path_replacement_during_hashing(self):
        ref = self.inputs()["verification"]["installer"]
        file = self.verification_dir / ref["path"]
        replacement = file.with_name("replacement.txt")
        replacement.write_bytes(file.read_bytes())
        read = os.read
        swapped = False

        def replace_while_reading(fd, size):
            nonlocal swapped
            data = read(fd, size)
            if not swapped:
                swapped = True
                os.replace(replacement, file)
            return data

        with patch.object(artifacts.os, "read", replace_while_reading):
            with self.assertRaises(EvidenceError) as raised:
                file_ref(self.verification_dir, ref)
        self.assertEqual(raised.exception.code, "ARTIFACT_CHANGED")

    def test_round_trip_fixture_read_only_and_idempotent(self):
        args = self.inputs()
        pin = seal_package(self.outbox, **args)
        self.assertEqual(pin["id"], "2026-12-01-field-cards-0123456789ab")
        self.assertEqual(set(pin), {"id", "manifest_sha256"})
        package_dir = self.outbox / pin["id"]
        manifest_path = package_dir / "release.json"
        raw = manifest_path.read_bytes()
        self.assertEqual(pin["manifest_sha256"], hashlib.sha256(raw).hexdigest())
        inode_and_times = [(p.stat().st_ino, p.stat().st_mtime_ns) for p in (package_dir, manifest_path)]
        manifest = self.read(pin, args)
        self.assertEqual(self.read(pin, args), manifest)
        self.assertEqual(seal_package(self.outbox, **args), pin)
        self.assertEqual([(p.stat().st_ino, p.stat().st_mtime_ns) for p in (package_dir, manifest_path)], inode_and_times)
        self.assertEqual([p.name for p in self.outbox.iterdir()], [pin["id"]])
        self.assertEqual(manifest["contract"], "venture-release/1")
        self.assertIs(manifest["fixture"], True)
        self.assertEqual(manifest["steps"], dict.fromkeys(("release", "site", "videos", "social", "feedback"), False))
        self.assertEqual(manifest["producer"]["run"], args["run"]["id"])
        self.assertEqual(manifest["producer"]["run_date"], args["run"]["date"])
        self.assertEqual(manifest["review"]["verification_id"], args["verification"]["invocation_id"])
        self.assertEqual(manifest["review"]["review_receipt"], args["review"]["review_receipt"])
        installer, = manifest["files"]
        source = self.verification_dir / args["verification"]["installer"]["path"]
        copied = package_dir / installer["path"]
        self.assertEqual(copied.read_bytes(), source.read_bytes())
        self.assertNotEqual(copied.stat().st_ino, source.stat().st_ino)

    def test_day_seven_notes_and_configured_steps(self):
        args = self.inputs(mode="configured", day=7)
        pin = seal_package(self.outbox, **args)
        manifest = self.read(pin, args)
        self.assertIs(manifest["fixture"], False)
        self.assertIs(manifest["campaign"]["final"], True)
        self.assertEqual(manifest["campaign"]["day"], 7)
        self.assertEqual(manifest["steps"], {"release": True, "site": True, "videos": True, "social": False, "feedback": True})
        paths = {n["role"]: self.outbox / pin["id"] / n["path"] for n in manifest["notes"]}
        self.assertEqual(set(paths), {"changelog", "review", "outcome", "promo-brief"})
        self.assertEqual(len(set(paths.values())), 4)
        for role, field in (("changelog", "changelog"), ("review", "review"), ("outcome", "lessons"), ("promo-brief", "promo_brief")):
            self.assertEqual(paths[role].read_bytes(), args["final"][field].encode("utf-8"))

    def test_seal_rejects_review_receipt_and_installer_mismatches(self):
        args = self.inputs()
        for key, field, wrong in (
                ("review", "verdict", "REWORK"), ("review", "scope_id", "another-scope"),
                ("scope", "run_id", "another-run"), ("review", "verification_id", "another-verification"),
                ("review", "installer_sha256", "e" * 64), ("review", "review_receipt", "b" * 64),
                ("review", "review_receipt", "not-a-digest"), ("verification", "accepted", False)):
            changed = copy.deepcopy(args)
            changed[key][field] = wrong
            with self.subTest(field=field, wrong=wrong), self.assertRaises(EvidenceError):
                seal_package(self.outbox, **changed)
        ref = args["verification"]["installer"]
        file = self.verification_dir / ref["path"]
        file.write_bytes(b"x" * ref["bytes"])
        with self.assertRaises(EvidenceError) as raised:
            seal_package(self.outbox, **args)
        self.assertEqual(raised.exception.code, "ARTIFACT_HASH")
        self.assertEqual(list(self.outbox.iterdir()), [])

    def test_revalidates_staged_copy_before_publication(self):
        args = self.inputs()
        ref = args["verification"]["installer"]
        new_file = artifacts._new_file

        @contextmanager
        def damage_copy(directory, name):
            with new_file(directory, name) as stream:
                yield stream
            if name == Path(ref["path"]).name:
                flags = os.O_WRONLY | os.O_NOFOLLOW
                with os.fdopen(os.open(name, flags, dir_fd=directory), "wb") as stream:
                    stream.write(b"x" * ref["bytes"])

        with patch.object(artifacts, "_new_file", damage_copy), self.assertRaises(EvidenceError) as raised:
            seal_package(self.outbox, **args)
        self.assertEqual(raised.exception.code, "ARTIFACT_HASH")
        self.assertEqual(list(self.outbox.iterdir()), [])

    def test_seal_rejects_wrong_mode_extension_and_day(self):
        args = self.inputs(day=7)
        for key, field, wrong in (
                ("run", "day", True), ("run", "day", 6), ("run", "date", "2026-12-06"),
                ("run", "date", "2026-11-31"), ("run", "id", "../escape"), ("campaign", "start", "2026-12-02"),
                ("campaign", "slug", "../esc"), ("campaign", "days", 6), ("campaign", "mode", "configured"),
                ("final", "review", ""), ("final", "lessons", None), ("final", "final", False),
                ("final", "day", 6), ("final", "date", "2026-12-06")):
            changed = copy.deepcopy(args)
            changed[key][field] = wrong
            with self.subTest(field=field, wrong=wrong), self.assertRaises(EvidenceError):
                seal_package(self.outbox, **changed)
        for mode, ext in (("configured", ".txt"), ("fixture", ".dmg")):
            changed = self.inputs(mode=mode)
            wrong = self.verification_dir / ("test" + ext)
            wrong.write_bytes(b"not a correctly typed installer")
            changed["verification"]["installer"] = make_ref(self.verification_dir, wrong)
            changed["review"]["installer_sha256"] = changed["verification"]["installer"]["sha256"]
            with self.subTest(mode=mode), self.assertRaises(EvidenceError) as raised:
                seal_package(self.outbox, **changed)
            self.assertEqual(raised.exception.code, "ARTIFACT_EXTENSION")
        self.assertFalse(self.outbox.exists())

    def test_same_id_mixed_run_campaign_and_mode(self):
        args = self.inputs()
        pin = seal_package(self.outbox, **args)
        for case in ("run", "campaign", "mode"):
            altered = copy.deepcopy(args)
            if case == "run":
                altered["run"]["id"] += "-same-prefix-different-run"
            elif case == "campaign":
                altered["campaign"]["id"] = altered["run"]["campaign_id"] = "new-week"
            else:
                altered["campaign"]["mode"] = altered["mode"] = "configured"
            with self.subTest(case=case), self.assertRaises(EvidenceError):
                self.read(pin, altered)
        with self.assertRaises(EvidenceError):
            self.read({**pin, "id": "../" + pin["id"]}, args)

    def test_manifest_byte_pin_and_installer_corruption(self):
        args = self.inputs()
        pin = seal_package(self.outbox, **args)
        manifest = self.read(pin, args)
        directory = self.outbox / pin["id"]
        release = directory / "release.json"
        pristine = release.read_bytes()
        release.write_bytes(pristine + b"\n")
        with self.assertRaises(EvidenceError) as raised:
            self.read(pin, args)
        self.assertEqual(raised.exception.code, "MANIFEST_HASH")
        release.write_bytes(pristine)
        installer = manifest["files"][0]
        (directory / installer["path"]).write_bytes(b"x" * installer["bytes"])
        with self.assertRaises(EvidenceError) as raised:
            self.read(pin, args)
        self.assertEqual(raised.exception.code, "ARTIFACT_HASH")

    def test_repinned_invalid_manifest_is_still_rejected(self):
        args = self.inputs(day=7)
        pin = seal_package(self.outbox, **args)
        manifest = self.read(pin, args)
        mutations = {
            "wrong-contract": lambda m: m.update(contract="venture-release/2"),
            "wrong-id": lambda m: m.update(id="somewhere-else"),
            "wrong-date": lambda m: m["producer"].update(run_date="2026-12-06"),
            "wrong-slug": lambda m: m["product"].update(slug="something-else"),
            "wrong-verdict": lambda m: m["review"].update(verdict="ALREADY_PUBLISHED"),
            "wrong-binding": lambda m: m["review"].update(installer_sha256="e" * 64),
            "wrong-final": lambda m: m["campaign"].update(final=1),
            "wrong-day": lambda m: m["campaign"].update(day=6),
            "wrong-fixture": lambda m: m.update(fixture=1),
            "fixture-effect": lambda m: m["steps"].update(site=True),
            "fixture-default": lambda m: m["steps"].pop("release"),
            "missing-installer": lambda m: m["files"][0].update(role="source"),
            "duplicate-installer": lambda m: m["files"].append(m["files"][0]),
            "duplicate-role": lambda m: m["notes"][1].update(role="changelog"),
            "malformed-role": lambda m: m["notes"][0].update(role=["changelog"]),
            "noncatalog-role": lambda m: m["notes"][2].update(role="lessons"),
            "bad-path": lambda m: m["notes"][0].update(path="notes/../notes/CHANGELOG.md"),
        }
        for case, change in mutations.items():
            altered = copy.deepcopy(manifest)
            change(altered)
            bad_pin = self.write_new_pin(pin, altered)
            with self.subTest(case=case), self.assertRaises(EvidenceError):
                self.read(bad_pin, args)

    def test_package_symlinks_and_unlisted_entries(self):
        args = self.inputs()
        pin = seal_package(self.outbox, **args)
        manifest = self.read(pin, args)
        package = self.outbox / pin["id"]
        extra = package / "notes" / "unlisted.md"
        extra.write_bytes(b"not in manifest")
        with self.assertRaises(EvidenceError):
            self.read(pin, args)
        extra.unlink()
        release = package / "release.json"
        backup = self.root / "manifest-copy.json"
        backup.write_bytes(release.read_bytes())
        release.unlink()
        release.symlink_to(backup)
        with self.assertRaises(EvidenceError):
            self.read(pin, args)
        release.unlink()
        release.write_bytes(backup.read_bytes())
        installer = package / manifest["files"][0]["path"]
        installer.unlink()
        installer.symlink_to(self.verification_dir / args["verification"]["installer"]["path"])
        with self.assertRaises(EvidenceError):
            self.read(pin, args)
        hidden = self.root / "otherwise-valid-package"
        package.rename(hidden)
        # Restore normal file bytes so only the package directory itself is a link.
        leaf = hidden / manifest["files"][0]["path"]
        leaf.unlink()
        leaf.write_bytes((self.verification_dir / args["verification"]["installer"]["path"]).read_bytes())
        package.symlink_to(hidden, target_is_directory=True)
        with self.assertRaises(EvidenceError):
            self.read(pin, args)

    def test_collision_with_empty_directory_never_overwrites(self):
        args = self.inputs()
        package_id = "2026-12-01-field-cards-0123456789ab"
        final = self.outbox / package_id
        final.mkdir(parents=True)
        original_inode = final.stat().st_ino
        with self.assertRaises(EvidenceError) as raised:
            seal_package(self.outbox, **args)
        self.assertEqual(raised.exception.code, "PACKAGE_CONFLICT")
        self.assertEqual(final.stat().st_ino, original_inode)
        self.assertEqual(list(final.iterdir()), [])
        candidate, = self.outbox.glob(f".{package_id}.stage-*")
        self.assertTrue((candidate / "release.json").is_file())

    def test_corrupt_existing_package_is_preserved_for_reconciliation(self):
        args = self.inputs()
        pin = seal_package(self.outbox, **args)
        directory = self.outbox / pin["id"]
        manifest = self.read(pin, args)
        installer = directory / manifest["files"][0]["path"]
        installer.write_bytes(b"corrupted")
        with self.assertRaises(EvidenceError) as raised:
            seal_package(self.outbox, **args)
        self.assertEqual(raised.exception.code, "PACKAGE_CONFLICT")
        self.assertEqual(installer.read_bytes(), b"corrupted")
        candidate, = self.outbox.glob(f".{pin['id']}.stage-*")
        self.assertEqual((candidate / "release.json").read_bytes(), (directory / "release.json").read_bytes())
        self.assertEqual((candidate / manifest["files"][0]["path"]).read_bytes(),
                         (self.verification_dir / args["verification"]["installer"]["path"]).read_bytes())

    def test_concurrent_different_candidates_cannot_replace_winner(self):
        args = self.inputs()
        other = copy.deepcopy(args)
        other["final"]["summary"] = "Different candidate"
        rendezvous = threading.Barrier(2)
        publish = artifacts._publish

        def compete(*params):
            rendezvous.wait(timeout=10)
            return publish(*params)

        with patch.object(artifacts, "_publish", compete), ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(seal_package, self.outbox, **item) for item in (args, other)]
            labels, winner = [], None
            for attempt in attempts:
                try:
                    winner = attempt.result(timeout=15)
                except EvidenceError as exc:
                    labels.append(exc.code)
                else:
                    labels.append("success")
        self.assertCountEqual(labels, ["success", "PACKAGE_CONFLICT"])
        expected = (args, other)[labels.index("success")]["final"]["summary"]
        self.assertEqual(self.read(winner, args)["product"]["summary"], expected)
        self.assertEqual(len(list(self.outbox.glob(".*.stage-*"))), 1)


if __name__ == "__main__":
    unittest.main()
