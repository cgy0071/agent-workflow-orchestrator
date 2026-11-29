"""Read-only executor inventory. Discovery is never an admission mechanism."""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path


def executor_type(spec):
    declared = spec.get("executor_type")
    if declared in ("bound", "ephemeral"):
        return declared
    terminal = spec.get("expected_identity", {}).get("terminal", "")
    return "ephemeral" if (spec.get("adapter") == "receipt" or
                           (spec.get("adapter") == "command" and
                            terminal.startswith("native-bridge-"))) else "bound"


def require_registered_delivery(task, event):
    from monitor_task import identity_matches
    binding = task["worker_binding"]
    receipt = event.get("receipt") or {}
    request = task["request"]
    if (not isinstance(receipt, dict) or not isinstance(receipt.get("executor_identity"), dict)
            or receipt.get("task_id") != request["task_id"]
            or receipt.get("nonce") != request["nonce"]
            or not identity_matches(receipt.get("executor_identity") or {},
                                    binding["spec"]["expected_identity"])):
        raise ValueError("unregistered_source: inspect delivery and obtain a verified worker receipt")
    completion = request.get("completion")
    if completion is not None:
        root = Path(request["cwd"]).resolve()
        def declared(entry):
            rel = entry if isinstance(entry, str) else entry["path"]
            path = (root / rel).resolve()
            path.relative_to(root)
            return path
        try:
            bound = declared(completion["binding_artifact"])
            expected = [declared(x) for x in completion.get("artifacts", [])]
            if (Path(receipt["binding_artifact"]["path"]).resolve() != bound or
                    [Path(x["path"]).resolve() for x in receipt["artifacts"]] != expected):
                raise ValueError("different artifact set")
        except (KeyError, ValueError, OSError, TypeError, RuntimeError) as exc:
            raise ValueError("unregistered_source: receipt does not match frozen delivery paths") from exc


def delivery_source(task, receipt):
    try:
        require_registered_delivery(task, {"receipt": receipt})
    except ValueError:
        return "unregistered_source"
    return task["worker_binding"].get("executor_type") or executor_type(task["worker_binding"]["spec"])


def alias(kind, value):
    if not value:
        return "unknown"
    return kind + "-" + hashlib.sha256(str(value).encode()).hexdigest()[:12]


def directory(value):
    return os.path.normcase(os.path.normpath(str(value))) if value else ""


def process_locator(spec, attempts):
    """Read only the registered native bridge's task-bound receipt; never run status_argv."""
    from workflow_evidence import task_key
    from process_util import pid_alive
    argv = spec.get("status_argv") or []
    if (len(argv) != 6 or argv[1] != "-B" or argv[3] != "--worker" or argv[5] != "status"
            or Path(argv[2]).resolve() != Path(__file__).with_name("native_worker.py").resolve()):
        return None
    root = Path(argv[4])
    try:
        active = json.loads((root / "active.json").read_text(encoding="utf-8"))
        if (active["task_id"], active["nonce"]) not in attempts:
            return None
        receipt = root / "jobs" / task_key(active) / "receipt" / "status.json"
        with receipt.open(encoding="utf-8") as stream:
            value = json.load(stream)
        if (value.get("identity") != spec["expected_identity"] or value.get("task_id") != active["task_id"]
                or value.get("nonce") != active["nonce"]):
            return None
        pid = value.get("pid")
        if type(pid) is int and 0 < pid < 2**32:
            # A reused PID must never establish that the original worker is online.
            ended = value.get("status") in ("done", "failed", "exited") or pid_alive(pid) is False
            return "pid-" + str(pid), "offline" if ended else "not_probed"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def overview(state, tasks, task=None, inventory=None):
    from workflow_scheduler import _read_database
    from workflow_control import label_transport
    from monitor_task import identity_matches
    with _read_database(state) as con:
        active = [json.loads(row[0]) for row in con.execute(
            "SELECT data FROM bindings WHERE status='active'")]
        query = "SELECT data FROM tasks" + (" WHERE id=?" if task is not None else "")
        requests = [json.loads(r[0])["request"] for r in con.execute(query, (task,) if task is not None else ())]
    selected = [t for t in tasks if task is None or t["task_id"] == task]
    bindings = {b["instance_id"]: b for b in active if b["mode"] == "worker" and not task}
    bindings.update({t["worker"]["instance_id"]: t["worker"] for t in selected})
    active_ids = {b["instance_id"] for b in active}
    registered, warnings, sessions = [], [], {}
    known = set()
    directories = {directory(t["cwd"]) for t in selected}
    for b in active:
        s = b["spec"]
        if s.get("adapter") == "herdr":
            known.add((s.get("executable"), s.get("session"), s.get("pane"),
                       s["expected_identity"].get("terminal")))
    def list_session(spec):
        group = (spec.get("executable"), spec.get("session"))
        if group not in sessions:
            try:
                trusted = shutil.which("herdr")
                if inventory is not None:
                    agents = inventory(spec)
                elif trusted and Path(trusted).resolve() == Path(spec["executable"]).resolve():
                    agents = label_transport().agents(spec)
                else:
                    agents = None
                sessions[group] = agents if isinstance(agents, list) and all(
                    isinstance(a, dict) and a.get("pane_id") and a.get("terminal_id")
                    for a in agents) else None
            except (OSError, ValueError, KeyError, RuntimeError, TimeoutError, subprocess.SubprocessError):
                sessions[group] = None
        return sessions[group]

    for key, b in bindings.items():
        s = b["spec"]
        identity = s["expected_identity"]
        cwd = directory(identity.get("launch_cwd") or identity.get("cwd"))
        directories.add(cwd)
        live = "not_probed"
        if s["adapter"] == "herdr" and key in active_ids:
            agents = list_session(s)
            if isinstance(agents, list):
                occupant = next((a for a in agents if a.get("pane_id") == s.get("pane")), None)
                if not occupant:
                    live = "offline"
                else:
                    actual = dict(kind=occupant.get("agent"), terminal=occupant.get("terminal_id"),
                                  pane=occupant.get("pane_id"), launch_cwd=occupant.get("cwd"))
                    live = "online" if identity_matches(actual, identity) else "pane_reused"
        locator = alias("pane" if s["adapter"] == "herdr" else "instance",
                        s.get("pane") or identity.get("terminal") or identity.get("job_id") or key)
        if executor_type(s) == "ephemeral":
            observed = process_locator(s, {(t["task_id"], t["nonce"]) for t in selected
                                           if t["worker"]["instance_id"] == key})
            if observed:
                locator, live = observed
        role = b["role"]
        if role not in {"executor", "worker", "reviewer", "validator", "engineer", "planner"}:
            role = alias("role", role)
        client = s.get("harness") or s["adapter"]
        if client not in {"codex", "claude", "agy", "pi", "omp", "opencode", "herdr", "offline",
                          "command", "receipt", "python-child", "grok"}:
            client = alias("client", client)
        registered.append(dict(role=role, type=b.get("executor_type", executor_type(s)), client=client,
                               directory=alias("dir", cwd), locator=locator, verification=live))
    # The controller may be the only registered terminal in this session.
    for b in active:
        s = b["spec"]
        if s.get("adapter") == "herdr":
            list_session(s)
    for group, agents in sessions.items():
        for a in agents or []:
            if (a.get("cwd") and directory(a["cwd"]) in directories and
                    (*group, a.get("pane_id"), a.get("terminal_id")) not in known):
                warnings.append(dict(type="unregistered_source", source="unbound_session",
                                     locator=alias("instance", a.get("terminal_id"))))
    roots = {Path(t["cwd"]) for t in selected}
    roots.update(Path(cwd) for cwd in directories if cwd)
    declared = set()
    for request in requests:
        completion = request.get("completion", {})
        for entry in [completion.get("binding_artifact"), *completion.get("artifacts", [])]:
            name = entry if isinstance(entry, str) else (entry or {}).get("path")
            if name:
                path = Path(request["cwd"]) / name
                declared.add(directory(path))
                roots.add(path.parent)
    by_task = {r["task_id"]: r for r in requests}
    for t in selected:
        for ev in t.get("events", []):
            if ev["data"]["report"]["status"] == "review_ready":
                try:
                    require_registered_delivery(dict(worker_binding=t["worker"],
                                                     request=by_task[t["task_id"]]), ev["data"])
                except ValueError:
                    warnings.append(dict(type="unregistered_source", source="unverified_delivery",
                                         locator=alias("event", ev["id"])))
    # Inspect only conventional filenames directly in frozen working/delivery directories.
    for root in sorted(roots):
        for name in ("CHECKIN.md", "CHECK-IN.md", "SIGNIN.md", "checkin.json", "HANDOFF.md", "RESULT.md"):
            p = root / name
            if directory(p) not in declared and p.is_file():
                kind = "external_delivery" if name in ("HANDOFF.md", "RESULT.md") else "checkin_file"
                warnings.append(dict(type="unregistered_source", source=kind, locator=alias("file", p)))
    return dict(registered=registered, warnings=warnings)
