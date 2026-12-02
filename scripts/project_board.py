"""Read-only multi-project board. Only typed metadata crosses the display boundary."""
import argparse
from contextlib import closing
import hashlib
import json
import os
import stat
from pathlib import Path
import sqlite3
import sys
import time

from project_outbox import KEY, folder, linked
from capability_policy import summary as tiers
from service_access import root_hash

GROUPS = {"decision": {"draft", "repair_required"}, "blocked": {"blocked", "migration_uncertain"},
          "review": {"review_ready"}, "running": {"ready", "queued", "active"},
          "idle": {"accepted", "landed", "finalized", "cancelled", "rejected"}}
LABEL = {"decision": "DECIDE", "blocked": "BLOCKED", "review": "REVIEW", "running": "RUNNING",
         "idle": "IDLE", "unknown": "UNKNOWN"}


def latest_brief(repo):
    """Display an allowlisted event classification, never copy prose from reports."""
    out = folder(repo)
    candidates = []
    for p in out.iterdir():
        if p.name.startswith(".") or p.suffix.lower() not in {".md", ".json"}:
            continue
        info = p.lstat()
        if stat.S_ISREG(info.st_mode) and not linked(info) and info.st_nlink == 1:
            candidates.append((info.st_mtime_ns, p.name, p, info))
    if not candidates:
        return "No report"
    _, _, path, info = max(candidates)
    label = "Report received"
    if path.suffix.lower() == ".json" and info.st_size <= 16384:
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if os.path.samestat(opened, info) and opened.st_nlink == 1 and path.resolve() == path:
                try:
                    data = json.loads(stream.read(16385))
                    event = data.get("board_event") if isinstance(data, dict) else None
                    if isinstance(event, str):
                        label = {"blocked":"Blocker reported", "decision":"Decision requested",
                                 "delivery":"Delivery reported", "accepted":"Review accepted",
                                 "progress":"Progress reported"}.get(event, label)
                except (ValueError, RecursionError):
                    pass
    return label + time.strftime(" %Y-%m-%d %H:%M", time.localtime(info.st_mtime))


def load(index, detail=None):
    index = Path(index).resolve()
    entries = json.loads(index.read_text(encoding="utf-8-sig"))["projects"]
    if not isinstance(entries, dict) or not all(KEY.fullmatch(k) for k in entries):
        raise ValueError("Invalid project index")
    if detail is not None and detail not in entries:
        raise KeyError("Unknown project")
    result = []
    for key in ([detail] if detail else sorted(entries)):
        row = dict(project=key, state="unknown", active=None, decisions=None, brief="No report")
        result.append(row)
        try:
            entry = entries[key]
            repo = (index.parent / entry["repository"]).resolve()
            try:
                row["brief"] = latest_brief(repo)
            except (OSError, ValueError):
                pass
            sched = entry["scheduler"]
            state = (index.parent / sched["state"]).resolve()
            db = state / "workflow.sqlite3"
            with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True, timeout=0.25)) as con:
                con.execute("PRAGMA query_only=ON")
                con.execute("BEGIN")
                ident = sched["project_id"]
                binding = con.execute("SELECT p.root_path,b.root_path,b.root_sha256 FROM v2_project p JOIN v2_project_content_root b USING(project_id) WHERE project_id=?", (ident,)).fetchone()
                if (not binding or Path(binding[0]).resolve() != state or Path(binding[1]).resolve() != repo
                        or root_hash(repo) != binding[2]):
                    continue
                counts = dict(con.execute("SELECT task_state,count(*) FROM v2_task WHERE project_id=? GROUP BY task_state", (ident,)))
                nums = {g: sum(counts.get(s, 0) for s in states) for g, states in GROUPS.items()}
                row.update(active=sum(nums.values())-nums["idle"], decisions=nums["decision"],
                           state=next((g for g in GROUPS if nums[g]), "idle"),
                           action="; ".join(label for st,label in (("draft","Confirm draft"),
                               ("repair_required","Decide rework")) if counts.get(st)) or "-")
                if counts.keys() - set.union(*GROUPS.values()):
                    row["state"] = "unknown"
                if detail:
                    row["tasks"] = [dict(label="Task "+hashlib.sha256(tid.encode()).hexdigest()[:8], digest=hashlib.sha256(tid.encode()).hexdigest(), state=s if s in set.union(*GROUPS.values()) else "unknown",
                                         evidence=bool(e)) for tid,s,e in con.execute(
                        "SELECT task_id,task_state,accepted_evidence_id FROM v2_task WHERE project_id=? ORDER BY updated_at DESC,task_id LIMIT 100", (ident,))]
                    row["executors"] = con.execute("SELECT count(*) FROM v2_agent WHERE project_id=? AND role='worker' AND lifecycle='active'", (ident,)).fetchone()[0]
                    row["capabilities"] = {k:len(v) for k,v in tiers(state).items()}
        except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
            pass
    return result


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True)
    parser.add_argument("--refresh", type=int, choices=range(2,361), metavar="SECONDS")
    args = parser.parse_args(argv)
    try:
        while True:
            rows = load(args.index)
            if args.refresh and sys.stdout.isatty():
                print("\033[2J\033[H", end="")
            print("PROJECT                   STATUS    ACTIVE  DECISIONS  NEXT DECISION             LATEST REPORT")
            for r in rows:
                print(f"{r['project']:24}  {LABEL[r['state']]:8}  {str(r['active'] if r['active'] is not None else '-'):6}  {str(r['decisions'] if r['decisions'] is not None else '-'):9}  {r.get('action','-'):24}  {r['brief']}", flush=True)
            if not args.refresh:
                return 0
            time.sleep(args.refresh)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, TypeError, KeyError):
        parser.exit(2, "Cannot read project index.\n")
