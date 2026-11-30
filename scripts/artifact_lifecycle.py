"""Host-owned artifact storage. The scheduler ledger remains the only authority."""
import argparse
import contextlib
import contextvars
import json
import hashlib
import os
from pathlib import Path
import re
import stat
import time

_scope = contextvars.ContextVar("awo_scratch", default=None)
DAY = 86400


def child_env(base=None):
    result = dict(os.environ if base is None else base)
    if _scope.get() is not None:
        result.update(dict.fromkeys(("TEMP", "TMP", "TMPDIR", "AWO_SCRATCH_DIR"), str(_scope.get())))
    return result


def plain(path):
    """Reject symlinks, junctions and other reparse points, including ancestors."""
    path = Path(path).absolute()
    for part in (*reversed(path.parents), path):
        if os.path.lexists(part):
            st = part.lstat()
            if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 1024:
                raise ValueError("linked artifact path")
    return path


def directory(plan):
    d = plan["derived"]
    date = d["created_at"][:10].replace("-", "")
    keys = (d["project_id"], date + "_" + d["task_id"])
    if not all(re.fullmatch(r"[A-Za-z0-9_-]{1,160}", x) for x in keys):
        raise ValueError("invalid artifact identity")
    return plain(Path(d["paths"]["root"]) / "runs" / keys[0] / keys[1])


def inventory(folder):
    """Reject special files; filenames are local metadata and never CLI output."""
    rows = []
    def visit(current):
        for p in sorted(current.iterdir()):
            plain(p)
            st = p.lstat()
            if stat.S_ISDIR(st.st_mode):
                visit(p)
            elif stat.S_ISREG(st.st_mode):
                rows.append((p.relative_to(folder).as_posix(), st.st_size))
            else:
                raise ValueError("special artifact")
    if plain(folder).is_dir():
        visit(folder)
    return rows


def atomic(path, value):
    import project_entry as entry
    plain(path)
    entry.save_json(path, value)


@contextlib.contextmanager
def session(plan):
    root = directory(plan)
    scratch = plain(root / "scratch")
    scratch.mkdir(parents=True, exist_ok=True)
    token = _scope.set(scratch)
    try:
        yield
    finally:
        _scope.reset(token)
        for name in ("scratch", "delivery"):
            plain(root / name)
        record = {"plan_sha256": plan["plan_sha256"], "files": {}}
        for name in ("scratch", "delivery"):
            try:
                record["files"][name] = inventory(root / name)
            except (OSError, ValueError):
                record["files"][name] = None
        atomic(root / "manifest.json", record)
        records = plain(root / "process")
        records.mkdir(exist_ok=True)
        atomic(records / ("scan-%d.json" % time.time_ns()), record)


def settled(plan):
    import project_entry as e
    d = plan["derived"]
    state = plain(Path(d["paths"]["root"]) / "state")
    a = e._latest_assignment(state, d)
    if not a or a["holds_slot"] or a["state"] not in ("completed", "rejected", "cancelled"):
        return None
    if not e._one(state, "SELECT 1 FROM v2_scheduler_intent WHERE assignment_id=? AND send_state='closed'",
                  (a["assignment_id"],)):
        return None
    journal = e.load_journal(Path(d["paths"]["root"]) / "run.json") or {}
    if journal.get("status") not in ("LANDED", "ACCEPTED_NOT_LANDED", "REPAIR_REQUIRED", "CODE_REVIEW_REJECTED"):
        return None
    return a["review_status"]


def archive_accepted(plan):
    """Mirror sealed delivery bytes by digest; never move or rewrite ledger evidence."""
    import project_entry as e
    if settled(plan) != "accepted":
        return
    d = plan["derived"]
    root = directory(plan)
    delivery = plain(Path(d["paths"]["delivery"]))
    state = Path(d["paths"]["root"]) / "state"
    rows = e._query(state, "SELECT evidence_id,path,sealed_sha256 FROM v2_evidence "
                    "WHERE task_id=? AND sealed=1 AND state='sealed'", (d["task_id"],))
    archive = plain(root / "archive")
    archive.mkdir(exist_ok=True)
    for row in rows:
        path = plain(Path(row["path"]))
        digest = row["sealed_sha256"]
        if not path.is_relative_to(delivery) or not re.fullmatch("[0-9a-f]{64}", digest):
            continue
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("sealed artifact differs")
        target = plain(archive / digest)
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise ValueError("archived artifact differs")
        else:
            e.save_bytes(target, data)
            target.chmod(0o444)


def clean(plan, apply=False, limit=500 * 1024 * 1024):
    import project_entry as e
    root = directory(plan)
    result = {"mode": "apply" if apply else "preview", "bytes": 0, "items": []}
    verdict = settled(plan) if root.is_dir() else None
    if not verdict:
        return dict(result, skipped="active, unsettled or unmanaged")
    now = time.time()
    scratch = plain(root / "scratch")
    manifest = plain(root / "manifest.json")
    if not manifest.is_file() or e.read_json(manifest).get("plan_sha256") != plan["plan_sha256"]:
        return dict(result, skipped="unverified manifest")
    state = Path(plan["derived"]["paths"]["root"]) / "state"
    protected = set()
    for row in e._query(state, "SELECT path FROM v2_evidence WHERE sealed=1 UNION "
                        "SELECT note_path AS path FROM v2_review WHERE state='sealed'"):
        p = Path(row["path"])
        protected.add((p if p.is_absolute() else state.parent / p).resolve())
    if any(p == root or p.is_relative_to(root / "scratch") or
           p.is_relative_to(root / "process") for p in protected):
        return dict(result, skipped="sealed evidence in reclamation scope")
    # Never delete a directory recursively. Even a newly appeared file survives.
    if scratch.is_dir() and (verdict == "accepted" or now - manifest.stat().st_mtime >= 7 * DAY):
        files = inventory(scratch)
        result["items"].append("scratch")
        result["bytes"] += sum(n for _, n in files)
        if apply:
            for rel, _ in files:
                plain(scratch / rel).unlink()
            for p in sorted(scratch.rglob("*"), key=lambda x: len(x.parts), reverse=True):
                if plain(p).is_dir():
                    p.rmdir()
            scratch.rmdir()
    process = plain(root / "process")
    rows = []
    if process.is_dir():
        for p in process.iterdir():
            if re.fullmatch(r"scan-[0-9]+\.json", p.name) and plain(p).is_file():
                st = p.stat()
                rows.append((max(st.st_atime, st.st_mtime), st.st_size, p))
    total = sum(n for _, n, _ in rows)
    for last, n, p in sorted(rows):
        if now - last >= 30 * DAY or total > limit:
            result["items"].append(p.name)
            result["bytes"] += n
            total -= n
            if apply:
                plain(p).unlink()
    return result


def main(argv=None):
    import project_entry as e
    parser = argparse.ArgumentParser(description="Preview or clean one settled local run")
    parser.add_argument("--plan", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        path = plain(args.plan)
        plan = e.load_plan(path)
        base = path.parent
        if path != base / "plan.json" or Path(plan["derived"]["paths"]["root"]) != base:
            raise ValueError("plan location mismatch")
        if not args.apply and (base / "run.lock").exists():
            result = {"skipped": "active"}
        else:
            guard = e.acquire_lock(plan) if args.apply else None
            try:
                result = clean(plan, args.apply)
                if "skipped" not in result:
                    repo = plain(base / "repo")
                    if not plain(repo / ".git").is_dir() or (repo / ".git" / "commondir").exists():
                        raise ValueError("expected an independent host clone")
                    cmd = ["worktree", "prune", "--verbose"]
                    if not args.apply:
                        cmd.append("--dry-run")
                    p = e.git(repo, *cmd)
                    result["prune_records"] = len((p["stdout"] + p["stderr"]).splitlines())
            finally:
                if guard:
                    e.release_lock(*guard)
        print(json.dumps(result))
        return 0
    except (ValueError, RuntimeError, OSError, e.EntryError) as exc:
        print(json.dumps({"error": type(exc).__name__}))
        return 2
