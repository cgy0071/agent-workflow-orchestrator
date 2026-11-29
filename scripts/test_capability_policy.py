import concurrent.futures
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import capability_policy as policy
import cli_lanes


class TierTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def configure(self, **tiers):
        (self.root / "capability-tiers.json").write_text(json.dumps(tiers))

    def test_concurrent_one_shot(self):
        self.configure(**{"cli.codex": "on_demand"})
        policy.confirm(self.root, "cli.codex", "task", "approval")
        def attempt(_):
            try:
                policy.require(self.root, "task", "cli.codex")
                return True
            except ValueError:
                return False
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(4))), 1)
        policy.confirm(self.root, "cli.codex", "task", "approval")
        self.assertFalse(attempt(None))

    def test_wrong_task_and_disabled(self):
        self.configure(**{"executor.ephemeral": "on_demand", "cli.codex": "disabled"})
        policy.confirm(self.root, "executor.ephemeral", "task", "approval")
        with self.assertRaises(ValueError):
            policy.require(self.root, "other", "executor.ephemeral")
        with self.assertRaises(ValueError):
            policy.worker(self.root, "task", {"executor_type": "ephemeral", "harness": "codex"})
        policy.require(self.root, "task", "executor.ephemeral")
        with self.assertRaises(ValueError):
            policy.require(self.root, "task", "executor.ephemeral")

    def test_discovery_does_not_probe_hidden(self):
        self.configure(**{"cli.codex": "disabled", "cli.agy": "on_demand"})
        with patch.object(cli_lanes, "discover_cli", side_effect=AssertionError), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli_lanes.main(["--state", str(self.root), "--clis", "codex,agy"]), 0)

    def test_summary_is_closed_vocabulary(self):
        self.assertEqual(set(policy.summary(self.root)["resident"]), set(policy.KEYS))
        self.assertEqual(list(self.root.iterdir()), [])
        self.configure(private_marker="disabled")
        with self.assertRaisesRegex(ValueError, "^Invalid capability tier configuration$"):
            policy.summary(self.root)
