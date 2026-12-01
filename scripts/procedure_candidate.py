"""Produce a content-free procedure outline from a native controller closure."""
import json
import sqlite3
from pathlib import Path

import awo_service as service
import merge_queue
from priority_scheduler import _verified_delivery
from workflow_scheduler import _read_database


def candidate(state, task):
    try:
        with _read_database(state) as con:
            return _candidate(con, task)
    except (ValueError, KeyError, IndexError, TypeError, OSError, sqlite3.Error,
            service.ServiceError, merge_queue.MergeError):
        raise ValueError("Verified independent acceptance is required.") from None


def _candidate(con, task):
    row = con.execute(
        "SELECT t.project_id,a.assignment_id,a.legacy_task_id,a.nonce,i.closure_json,i.contract_json "
        "FROM v2_task t JOIN v2_evidence e ON e.evidence_id=t.accepted_evidence_id AND e.task_id=t.task_id "
        "JOIN v2_assignment a ON a.assignment_id=e.assignment_id AND a.task_id=t.task_id "
        "JOIN v2_scheduler_intent i ON i.assignment_id=a.assignment_id AND i.attempt_id=a.legacy_task_id "
        "WHERE t.task_id=? AND t.task_state IN ('accepted','landed','finalized') AND a.state='completed' "
        "AND a.review_status='accepted' AND a.holds_slot=0 AND i.send_state='closed'", (task,)).fetchone()
    if not row:
        raise ValueError
    closure = json.loads(row["closure_json"])
    request = json.loads(row["contract_json"])["request"]
    if (closure["outcome"] != "accepted" or request["task_id"] != row["legacy_task_id"]
            or request["nonce"] != row["nonce"]):
        raise ValueError
    review, files = _verified_delivery(con, row["legacy_task_id"], closure["event_id"])
    rr = con.execute("SELECT * FROM v2_review WHERE task_id=? AND assignment_id=? AND event_id=?",
                     (task, row["assignment_id"], closure["event_id"])).fetchall()
    if len(rr) != 1:
        raise ValueError
    sealed = rr[0]
    actor = review["actor"]
    if (review["verdict"] != "accept" or sealed["verdict"] != "accept" or sealed["state"] != "sealed"
            or closure["review_sha256"] != review["sha256"] or sealed["note_sha256"] != review["sha256"]
            or sealed["note_path"] != review["path"] or json.loads(sealed["actor_json"]) != actor):
        raise ValueError
    merge_queue._independent(con, row["project_id"], task, service._agent_id_for_binding(actor["instance_id"]), actor)
    evidence = con.execute("SELECT path,sealed_sha256,current_sha256,bytes,state,sealed FROM v2_evidence "
                           "WHERE task_id=? AND assignment_id=?", (task, row["assignment_id"])).fetchall()
    expected = sorted((str(path), digest, current, size, state) for path, digest, current, size, state in files)
    if (not files or len(files) != len(evidence) or any(item["sealed"] != 1 for item in evidence)
            or sorted(tuple(item)[:5] for item in evidence) != expected):
        raise ValueError
    frozen = con.execute("SELECT data FROM tasks WHERE id=?", (row["legacy_task_id"],)).fetchone()
    request = json.loads(frozen["data"])["request"]
    binding = request["completion"]["binding_artifact"]
    binding_path = (Path(request["cwd"]) / (binding if isinstance(binding, str) else binding["path"])).resolve()
    deliverables = [path for path, *_ in files if path != binding_path]
    suffixes = {path.suffix.lower() for path in deliverables}
    steps = ["Freeze the expected deliverables and their completion criteria.",
             "Bind the delivery receipt to the task attempt."]
    if len(files) > 1:
        steps.append("Verify the digest of each delivered artifact against the receipt.")
    if suffixes & {".py", ".js", ".ts", ".rs", ".go", ".java", ".c", ".cpp"}:
        steps.append("Exercise the changed behavior through its public entry point and record the result.")
    if any(path.name.lower().startswith("test_") and path.suffix.lower() == ".py" for path in deliverables):
        steps.append("Run the delivered regression tests against the changed behavior and record the outcome.")
    if suffixes & {".md", ".rst", ".adoc"}:
        steps.append("Render the documentation and check its examples and relative links.")
    if suffixes & {".csv", ".tsv"}:
        steps.append("Check the table headers, field counts and missing values against the delivery contract.")
    steps.extend(["Obtain an independent review of the sealed delivery.",
                  "Confirm the controller closed the accepted assignment."])
    return {"kind": "procedure_candidate", "steps": steps}
