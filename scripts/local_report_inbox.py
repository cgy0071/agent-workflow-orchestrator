"""Wait for one local UTF-8 report and acknowledge it by archiving its file."""
import argparse
import json
import math
import os
from pathlib import Path
import stat
import sys
import time


def wait(folder, archive, timeout):
    folder = folder.resolve(strict=True)
    archive = archive.resolve()
    if not folder.is_dir() or folder == archive or archive in folder.parents:
        raise ValueError("Choose an inbox and a separate archive directory.")
    archive.mkdir(parents=True, exist_ok=True)
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        for path in sorted(folder.iterdir()):
            if path.name.startswith(".") or path.suffix.lower() not in (".md", ".json"):
                continue
            try:
                if not stat.S_ISREG(path.lstat().st_mode) or path.is_symlink():
                    continue
                target = archive / path.name
                if os.path.lexists(target):
                    if target.is_symlink() or not path.samefile(target):
                        raise ValueError("Archive name conflict: " + path.name)
                    # Recover a process interruption between linking and unlinking.
                    path.unlink()
                    continue
                raw = path.read_bytes()
                body = raw.decode("utf-8-sig")
                if path.suffix.lower() == ".json":
                    json.loads(body)
                # Atomic no-overwrite receipt, also arbitrates competing readers.
                try:
                    os.link(path, target)
                except FileExistsError:
                    continue
                path.unlink(missing_ok=True)
                return dict(status="received", name=path.name, archive=str(target), body=body)
            except FileNotFoundError:
                continue
        if deadline is not None and time.monotonic() >= deadline:
            return None
        time.sleep(0.25 if deadline is None else min(0.25, max(0, deadline - time.monotonic())))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    w = p.add_subparsers(dest="command", required=True).add_parser("wait")
    w.add_argument("--dir", required=True, type=Path)
    w.add_argument("--archive", required=True, type=Path)
    w.add_argument("--timeout", type=float, help="Seconds; omit to block, zero to check once")
    args = p.parse_args(argv)
    if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout < 0):
        p.error("timeout must be finite and nonnegative")
    try:
        report = wait(args.dir, args.archive, args.timeout)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(report or {"status": "timeout"}), flush=True)
    return 0 if report else 1
