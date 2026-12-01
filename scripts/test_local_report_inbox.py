import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import os
import time

from local_report_inbox import wait


class LocalInboxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.archive = self.folder / "read"

    def test_competing_waiters_receive_once_after_atomic_publication(self):
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("awo_project.py")),
               "inbox", "wait", "--dir", str(self.folder), "--archive", str(self.archive),
               "--timeout", "2"]
        with subprocess.Popen(cmd, stdout=subprocess.PIPE) as a, subprocess.Popen(cmd, stdout=subprocess.PIPE) as b:
            tmp = self.folder / "draft.tmp"
            tmp.write_text("签收", encoding="utf-8")
            time.sleep(.3)
            self.assertIsNone(a.poll())
            self.assertIsNone(b.poll())
            tmp.rename(self.folder / "report.md")
            rows = [json.loads(p.communicate(timeout=5)[0]) for p in (a, b)]
            self.assertEqual(sorted([a.returncode, b.returncode]), [0, 1])
            self.assertEqual([r["body"] for r in rows if r["status"] == "received"], ["签收"])
            self.assertEqual((self.archive / "report.md").read_text(encoding="utf-8"), "签收")

    def test_collision_and_invalid_input_preserved(self):
        self.archive.mkdir()
        original = self.archive / "report.json"
        original.write_bytes(b"{}")
        path = self.folder / original.name
        path.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "conflict"):
            wait(self.folder, self.archive, 0)
        self.assertEqual(original.read_bytes(), b"{}")
        original.unlink()
        with self.assertRaises(ValueError):
            wait(self.folder, self.archive, 0)
        self.assertEqual(path.read_bytes(), b"bad")

    def test_interrupted_archive_is_not_delivered_twice(self):
        self.archive.mkdir()
        path = self.folder / "event.md"
        path.write_bytes(b"done")
        os.link(path, self.archive / path.name)
        self.assertIsNone(wait(self.folder, self.archive, 0))
        self.assertFalse(path.exists())
