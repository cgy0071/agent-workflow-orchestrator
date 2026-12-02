import tempfile
import unittest
from pathlib import Path
import project_outbox as b


class OutboxTests(unittest.TestCase):
    def test_cross_project_same_name_restart_and_untrusted_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            idx = root / "registry.json"
            arc = root / "received"
            for k in ("alpha", "beta"):
                project = root / k
                project.mkdir()
                b.register(idx, k, project)
                path = project / ".maid-outbox"
                (path / "bad.json").write_bytes(b"{")
                (path / "report.md").write_text("from " + k)
            self.assertEqual(b.inspect(idx), {"alpha": True, "beta": True})
            for k in ("alpha", "beta"):
                r = b.poll(idx, arc, 0)
                self.assertEqual((r["project"], r["body"]), (k, "from " + k))
            self.assertIsNone(b.poll(idx, arc, 0))
            self.assertTrue((root / "alpha/.maid-outbox/report.md").exists())
            with self.assertRaises(ValueError):
                b.register(idx, "another", root / "alpha")
            with self.assertRaises(ValueError):
                b.poll(idx, root / "alpha", 0)
            b.send(root / "beta", "second report")
            self.assertEqual(b.poll(idx, arc, 0)["body"], "second report")
