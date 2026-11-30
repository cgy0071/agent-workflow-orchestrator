"""Project-state capability policy. Local Owner approvals are single-use."""
import argparse
from contextlib import closing
import json
import re
import sqlite3
import time
from pathlib import Path

TIERS = ("resident", "on_demand", "disabled")
KEYS = tuple("cli." + x for x in ("agy", "claude", "codex", "pi", "omp")) + (
    "executor.bound", "executor.ephemeral", "knowledge.doc", "knowledge.note",
    "knowledge.pdf", "mcp.tools", "notify.external")


def rules(state):
    try:
        raw = (Path(state) / "capability-tiers.json").read_bytes() if state else b"{}"
    except FileNotFoundError:
        raw = b"{}"
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or any(k not in KEYS or v not in TIERS for k, v in data.items()):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise ValueError("Invalid capability tier configuration") from None
    return {k: data.get(k, "resident") for k in KEYS}


def summary(state):
    tiers = rules(state)
    return {t: [k for k in KEYS if tiers[k] == t] for t in TIERS}


def confirm(state, key, task, approval):
    if not all(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", s)
               for s in (task, approval)) or rules(state).get(key) != "on_demand":
        raise ValueError("Expected a task, approval ID and on-demand capability")
    with closing(sqlite3.connect(Path(state) / "capability-approvals.sqlite3")) as con, con:
        con.execute("CREATE TABLE IF NOT EXISTS grants (id TEXT PRIMARY KEY, capability TEXT,"
                    "task TEXT, expires INTEGER, spent INTEGER)")
        con.execute("INSERT OR IGNORE INTO grants VALUES(?,?,?,?,0)",
                    (approval, key, task, int(time.time()) + 300))


def require(state, task, *keys):
    tiers = rules(state)
    if any(tiers.get(k) == "disabled" for k in keys):
        raise ValueError("Capability disabled")
    needed = {k for k in keys if tiers.get(k) == "on_demand"}
    if not needed:
        return
    db = Path(state) / "capability-approvals.sqlite3"
    if not task or not db.is_file():
        raise ValueError("Single-use Owner confirmation required")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        for key in sorted(needed):
            if not con.execute("UPDATE grants SET spent=1 WHERE id=(SELECT id FROM grants "
                               "WHERE capability=? AND task=? AND spent=0 AND expires>? "
                               "ORDER BY expires,id LIMIT 1)", (key, task, int(time.time()))).rowcount:
                raise ValueError("Single-use Owner confirmation required")


def tool_keys(tool):
    if tool.startswith("doc_"):
        return ("mcp.tools", "knowledge.doc")
    if tool == "kb.evidence.text":
        return ("mcp.tools", "knowledge.note")
    if tool == "kb.evidence.pdf":
        return ("mcp.tools", "knowledge.pdf")
    if tool.startswith("kb."):
        # Generic plugin reads have no trusted format discriminator here.
        return ("mcp.tools", "knowledge.note", "knowledge.pdf")
    return ("mcp.tools",)


def worker(state, task, spec):
    from executor_visibility import executor_type
    key = "executor." + executor_type(spec)
    cli = "cli." + str(spec.get("harness", ""))
    require(state, task, key, *([cli] if cli in KEYS else []))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--confirm-once", choices=KEYS, required=True)
    parser.add_argument("--approval-id", required=True)
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--owner-token-file", required=True)
    a = parser.parse_args(argv)
    import awo_service as service
    import owner_access
    from mcp_gateway import read_token_file
    with closing(service._connect(service._db_path(a.state), readonly=True)) as con:
        owner_access.authenticate(con, a.project_root, read_token_file(a.owner_token_file))
    confirm(a.state, a.confirm_once, a.task, a.approval_id)
    return 0
