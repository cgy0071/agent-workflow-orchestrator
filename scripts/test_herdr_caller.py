import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import herdr_caller as h


class CallerTests(unittest.TestCase):
    def setUp(self):
        self.spec = dict(executable=str(Path("fixture.exe").resolve()), session="test-session",
                         pane="pane-a", expected_identity=dict(terminal="term-a", kind="codex",
                         launch_cwd="fixture", conversation_id="thread-a"))
        self.agent = dict(agent="codex", pane_id="pane-a", terminal_id="term-a", cwd="fixture",
                          conversation_id="thread-a")
        self.info = dict(pane_id="pane-a", shell_pid=100,
                         foreground_processes=[dict(name="codex.exe", pid=200)])
        self.rows = [(400, 300, 40), (300, 200, 30), (200, 100, 20), (100, 1, 10)]

    def run_check(self, changed=False):
        calls = []
        def read(argv, **kwargs):
            self.assertEqual(argv[1:3], ["--session", "test-session"])
            calls.append(argv)
            if "get" in argv:
                result = dict(agent=self.agent)
            else:
                result = dict(process_info=dict(self.info))
                if changed and len(calls) == 4:
                    result["process_info"]["shell_pid"] += 1
            return json.dumps(dict(result=result)).encode()
        with patch.object(h.subprocess, "check_output", side_effect=read), patch.object(
                h, "ancestry", return_value=self.rows), patch.object(h.os, "getpid", return_value=400):
            h.verify(self.spec)

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_environment_exact_chain(self):
        self.run_check()

    def test_broken_parent_and_recycled_pid(self):
        for rows in (self.rows[:2], [self.rows[0], (300, 100, 30), self.rows[-1]],
                     [*self.rows[:-1], (100, 1, 50)]):
            self.assertFalse(h.proves(400, rows, {200}, 100))

    def test_changed_terminal_or_conversation(self):
        for key in ("terminal_id", "conversation_id", "pane_id"):
            with patch.dict(self.agent, {key: "different"}), self.assertRaises(ValueError):
                self.run_check()

    def test_mid_check_reuse(self):
        with self.assertRaises(ValueError):
            self.run_check(changed=True)

    def test_forged_environment_without_ancestry(self):
        self.rows = self.rows[:1]
        with patch.dict(os.environ, {"HERDR_ENV":"1", "HERDR_PANE_ID":"pane-a"}), self.assertRaises(ValueError):
            self.run_check()

    def test_ambiguous_foreground(self):
        self.info["foreground_processes"].append(dict(name="codex.exe", pid=350))
        with self.assertRaises(ValueError):
            self.run_check()
