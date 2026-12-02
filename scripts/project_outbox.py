"""Project-owned report producers and an index-driven secretary reader."""
import json
import os
import re
import sqlite3
import stat
import time
import uuid
from pathlib import Path

LIMIT = 256 * 1024
KEY = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 1024)


def folder(root, create=False):
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Repository is not a directory")
    out = root / ".maid-outbox"
    if create:
        out.mkdir(mode=0o700, exist_ok=True)
    info = out.lstat()
    if linked(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Unsafe project outbox")
    return out


def routes(index):
    data = json.loads(index.read_text(encoding="utf-8-sig"))["projects"]
    seen = set()
    for key, entry in data.items():
        if not KEY.fullmatch(key):
            raise ValueError("Invalid project key")
        root = (index.parent / entry["repository"]).resolve()
        if root in seen:
            raise ValueError("Duplicate project directory")
        seen.add(root)
        yield key, root


def inspect(index, initialize=False):
    result = {}
    for key, root in list(routes(index)):
        try:
            out = folder(root, initialize)
            result[key] = os.access(out, os.R_OK | os.W_OK)
        except (OSError, ValueError):
            result[key] = False
    return result


def send(root, body):
    data = body.encode("utf-8")
    if not data.strip() or len(data) > LIMIT:
        raise ValueError("Expected a nonempty UTF-8 report up to 256 KiB")
    out = folder(root, True)
    name = uuid.uuid4().hex
    tmp = out / ("." + name)
    with tmp.open("xb") as stream:
        stream.write(data)
    tmp.rename(out / (name + ".md"))
    return name + ".md"


def poll(index, archive, timeout):
    # Secretary-owned SQLite receipts work even when source and archive are
    # on different volumes. Never rename, unlink or hard-link a project file.
    archive = archive.resolve()
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        projects = list(routes(index))
        if any(archive == root or root in archive.parents for _, root in projects):
            raise ValueError("Receipt archive must be outside registered projects")
        archive.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(archive / "project-reports.sqlite3")
        try:
            con.execute("CREATE TABLE IF NOT EXISTS reports(project TEXT, root TEXT, name TEXT, body TEXT, PRIMARY KEY(project,root,name))")
            for key, root in projects:
                try:
                    out = folder(root)
                    names = sorted(out.iterdir())
                except (OSError, ValueError):
                    continue
                for path in names:
                    if path.name.startswith(".") or path.suffix.lower() not in (".json", ".md"):
                        continue
                    identity = (key, str(root), path.name)
                    if con.execute("SELECT 1 FROM reports WHERE project=? AND root=? AND name=?", identity).fetchone():
                        continue
                    try:
                        info = path.lstat()
                        if linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
                            continue
                        with path.open("rb") as f:
                            opened = os.fstat(f.fileno())
                            if not os.path.samestat(info, opened) or opened.st_nlink != 1 or path.resolve() != root / ".maid-outbox" / path.name:
                                continue
                            data = f.read(LIMIT + 1)
                        if len(data) > LIMIT:
                            continue
                        body = data.decode("utf-8-sig")
                        if path.suffix.lower() == ".json":
                            json.loads(body)
                    except (OSError, ValueError, RecursionError):
                        continue
                    if con.execute("INSERT OR IGNORE INTO reports VALUES (?,?,?,?)", (*identity, body)).rowcount:
                        con.commit()
                        return dict(status="received", project=key, name=path.name, body=body)
        finally:
            con.close()
        if deadline is not None and time.monotonic() >= deadline:
            return None
        time.sleep(0.25)

def register(index, key, repository):
    if not KEY.fullmatch(key):
        raise ValueError("Invalid project key")
    index = index.resolve()
    root = repository.resolve(strict=True)
    index.parent.mkdir(parents=True, exist_ok=True)
    lock = index.with_suffix(index.suffix + ".register-lock")
    with lock.open("x"):
        pass
    tmp = index.with_name("." + uuid.uuid4().hex + ".tmp")
    try:
        old = index.read_bytes() if index.exists() else None
        data = json.loads(old.decode("utf-8-sig")) if old is not None else {"projects": {}}
        projects = data["projects"]
        for name, entry in projects.items():
            same = (index.parent / entry["repository"]).resolve() == root
            if (key == name) != same:
                raise ValueError("Project key or root already belongs to another registration")
        folder(root, True)
        if key not in projects:
            projects[key] = {"repository": str(root), "runs": {}}
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if (index.read_bytes() if index.exists() else None) != old:
                raise ValueError("Index changed; retry registration")
            os.replace(tmp, index)
        return {"project": key, "outbox": ".maid-outbox", "registered": True}
    finally:
        tmp.unlink(missing_ok=True)
        lock.unlink()
