"""Portable entry-point and skill installation tests (no registration or remote writes)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EntryPoints(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, "-B", *args], cwd=ROOT, capture_output=True, text=True, timeout=15)

    def test_main_entry_uses_generic_journal_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "task loops"
            base = ("-m", "venture_loop", "loops", "--root", str(root))
            ensure = self.cli(*base, "ensure", "sample", "--objective", "Verify the local sample")
            self.assertEqual(ensure.returncode, 0, ensure.stderr)
            self.assertTrue(json.loads(ensure.stdout)["created"])
            start = self.cli(*base, "start", "sample")
            self.assertEqual(start.returncode, 0, start.stderr)
            saved = json.loads(start.stdout)
            resumed = json.loads(self.cli(*base, "next", "sample").stdout)
            self.assertEqual((resumed["run_id"], resumed["token"]), (saved["run_id"], saved["token"]))
            self.assertFalse((root / "journal.sqlite3").exists())  # No Studio runtime state.
            self.assertFalse((root / "outbox").exists())

    def test_install_is_opt_in_and_no_clobber(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder).resolve()
            base = ("scripts/install_skill.py", "--skills-dir", str(dest))
            preview = self.cli(*base, "--dry-run")
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertFalse((dest / "venture-loop").exists())
            installed = self.cli(*base)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            for name in ("SKILL.md", "references/quickstart.md", "references/portability-security.md"):
                self.assertEqual((dest / "venture-loop" / name).read_bytes(), (ROOT / "skills" / "venture-loop" / name).read_bytes())
            refused = self.cli(*base)
            self.assertEqual(refused.returncode, 1)
            self.assertIn("Refusing to overwrite", refused.stderr)


if __name__ == "__main__":
    unittest.main()
