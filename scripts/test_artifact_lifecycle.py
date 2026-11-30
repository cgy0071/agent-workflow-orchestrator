"""Offline lifecycle fixtures: no real user directories or agent calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import artifact_lifecycle as art


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.plan = {"derived": {"created_at": "2026-01-20", "project_id": "project",
                                 "task_id": "task", "paths": {"root": str(self.base)}},
                     "plan_sha256": "fixture"}
        self.root = art.directory(self.plan)
        (self.root / "delivery").mkdir(parents=True)
        self.proof = self.root / "delivery" / "RESULT.md"
        self.proof.write_bytes(b"retained")
        self.tmp = self.root / "scratch" / "temp.txt"
        with art.session(self.plan):
            self.tmp.write_bytes(b"1234")
        self.manifest = self.root / "manifest.json"

    def collect(self, verdict, apply=False, protected=(), limit=500000):
        with patch.object(art, "settled", return_value=verdict), patch(
                "project_entry._query", return_value=[{"path": str(p)} for p in protected]):
            return art.clean(self.plan, apply, limit)

    def test_scoped_real_child_and_manifest(self):
        with art.session(self.plan):
            result = subprocess.check_output([sys.executable, "-B", "-c",
                "import os,json;print(json.dumps([os.environ[k] for k in "
                "('TEMP','TMP','TMPDIR','AWO_SCRATCH_DIR')]))"], env=art.child_env())
        self.assertEqual(json.loads(result), [str(self.tmp.parent)] * 4)
        self.assertEqual(art.child_env({}), {})
        self.assertEqual(json.loads(self.manifest.read_text())["files"]["delivery"],
                         [["RESULT.md", 8]])

    def test_accepted_preview_apply_and_repeat(self):
        self.assertEqual(self.collect("accepted")["bytes"], 4)
        self.assertTrue(self.tmp.exists())
        self.assertEqual(self.collect("accepted", True)["bytes"], 4)
        self.assertFalse(self.tmp.exists())
        self.assertEqual(self.collect("accepted", True)["bytes"], 0)
        self.assertEqual(self.proof.read_bytes(), b"retained")

    def test_unsettled_and_sealed_never_age_out(self):
        os.utime(self.manifest, (1, 1))
        for verdict, refs in ((None, []), ("accepted", [self.tmp])):
            self.assertIn("skipped", self.collect(verdict, True, refs))
            self.assertTrue(self.tmp.exists())

    def test_ttl_and_lru(self):
        self.collect("repair", True)
        self.assertTrue(self.tmp.exists())
        old = time.time() - 8 * art.DAY
        os.utime(self.manifest, (old, old))
        self.collect("repair", True)
        self.assertFalse(self.tmp.exists())
        process = self.root / "process"
        old = process / "scan-1.json"
        old.write_bytes(b"old")
        os.utime(old, (1, 1))
        keep = process / "review.md"
        keep.write_text("not disposable")
        self.collect("repair", True, limit=0)
        self.assertEqual(list(process.iterdir()), [keep])

    def test_invalid_identity_rejected(self):
        self.plan["derived"]["task_id"] = "../escape"
        with self.assertRaises(ValueError):
            art.directory(self.plan)
