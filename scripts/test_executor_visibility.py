"""Offline identity, attribution and privacy regression cases."""
import json
import unittest
from pathlib import Path

import executor_visibility as visibility
import test_scheduler as fixtures
import workflow_control as control
import workflow_scheduler as scheduler
import workflow_status


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.SchedulerTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.addCleanup(self.f.tearDown)

    def test_unverified_receipt_cannot_be_accepted(self):
        f = self.f
        req = f.request()
        scheduler.dispatch(f.state, req, f.message(req), *f.actor(), transport=f.fake)
        req = f.confirm(req)
        ev = control.publish_event(f.state, req, {"status": "review_ready"},
                                   {"task_id": req["task_id"], "nonce": req["nonce"]})
        control.acknowledge(f.state, ev, *f.actor())
        path = Path(req["cwd"]) / "REVIEW.md"
        path.write_text(f.message(req) + "\nVerdict: accept\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unregistered_source"):
            control.record_review(f.state, ev, *f.actor(), path, "accept")
        (path.parent / "CHECKIN.md").write_text("private-test-content", encoding="utf-8")
        view = workflow_status.summarize(f.state)["executor_overview"]
        self.assertEqual({w["source"] for w in view["warnings"]}, {"checkin_file", "unverified_delivery"})
        self.assertNotIn("private-test-content", json.dumps(view))
        self.assertNotIn(str(f.root), str(view))

    def test_inventory_and_reused_pane(self):
        f = self.f
        spec = dict(f.specs["executor"], adapter="herdr", pane="one", session="local", executable="unused")
        with control.database(f.state) as con:
            row = con.execute("SELECT id,data FROM bindings WHERE role='executor'").fetchone()
            record = json.loads(row[1])
            record["spec"] = spec
            con.execute("UPDATE bindings SET data=? WHERE id=?", (json.dumps(record), row[0]))
        original = spec["expected_identity"]
        observation = dict(agent=original["kind"], terminal_id=original["terminal"],
                           cwd=original["launch_cwd"], pane_id="one", name="private-label")
        def probe(items):
            v = visibility.overview(f.state, [], inventory=lambda _: items)
            self.assertNotIn("private-label", str(v))
            return next(x for x in v["registered"] if x["role"] == "executor")["verification"], v["warnings"]
        self.assertEqual(probe([observation]), ("online", []))
        self.assertEqual(probe([]), ("offline", []))
        live, warnings = probe([dict(observation, terminal_id="different")])
        self.assertEqual(live, "pane_reused")
        self.assertEqual(warnings[0]["type"], "unregistered_source")
        self.assertEqual(probe([dict(observation, cwd="elsewhere", pane_id="two")]), ("offline", []))

    def test_native_process_requires_exact_attempt_and_receipt(self):
        from workflow_evidence import task_key
        f = self.f
        active = {"task_id": "example-task", "nonce": "synthetic-attempt"}
        root = f.root / "local-bridge"
        dest = root / "jobs" / task_key(active) / "receipt"
        dest.mkdir(parents=True)
        (root / "active.json").write_text(json.dumps(active), encoding="utf-8")
        identity = {"terminal": "native-bridge-test"}
        spec = {"expected_identity": identity, "status_argv": [
            "never-invoked", "-B", str(Path(__file__).with_name("native_worker.py")),
            "--worker", str(root), "status"]}
        target = (active["task_id"], active["nonce"])
        status = dict(active, pid=12345, status="done", identity=identity)
        file = dest / "status.json"
        file.write_text(json.dumps(status), encoding="utf-8")
        self.assertEqual(visibility.process_locator(spec, {target}), ("pid-12345", "offline"))
        self.assertIsNone(visibility.process_locator(spec, set()))
        file.write_text(json.dumps(dict(status, nonce="different")), encoding="utf-8")
        self.assertIsNone(visibility.process_locator(spec, {target}))

    def test_receipt_and_native_one_shot(self):
        self.assertEqual(visibility.executor_type({"adapter": "receipt"}), "ephemeral")
        self.assertEqual(visibility.executor_type({"adapter": "herdr"}), "bound")
        req = self.f.request()
        data = dict(request=req, worker_binding={"spec": req["worker"]})
        receipt = dict(task_id=req["task_id"], nonce=req["nonce"], executor_identity=req["worker"]["expected_identity"])
        receipt.update(binding_artifact={"path": str(Path(req["cwd"]) / "HANDOFF.md")},
                       artifacts=[{"path": str(Path(req["cwd"]) / "RESULT.md")}])
        visibility.require_registered_delivery(data, {"receipt": receipt})
        with self.assertRaisesRegex(ValueError, "unregistered_source"):
            visibility.require_registered_delivery(data, {"receipt": dict(receipt, artifacts=[{"path": "outside"}])})
        for mutation in (dict(nonce="another"), dict(executor_identity={"terminal": "another"})):
            with self.assertRaises(ValueError):
                visibility.require_registered_delivery(data, {"receipt": dict(receipt, **mutation)})
