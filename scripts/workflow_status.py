"""Read-only task phases, next actors, and observation age; never native heartbeats."""
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re

SUMMARY_READ = 65536  # bytes of a taskbook read for its title and opening lines
# Routing lines repeat what the ledger already shows; skip them when summarizing.
ROUTING = re.compile(r"(task id|nonce|cwd|assigned directory|completion marker|status|owner authorization|roles?|"
                     r"date|\u65e5\u671f)[^:\uff1a]{0,60}[:\uff1a]", re.I)
# Identifiers that mean nothing to a reader: digests/nonces (also shortened "b61826b0..."), and absolute paths.
NOISE = [re.compile(p) for p in (r"`?(?:\b[a-z]+_)?(?<![0-9A-Za-z])(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{7,}"
                                 r"(?![0-9A-Za-z])(?:\u2026|\.\.\.)?`?",
                                 r"`?[A-Za-z]:[\\/][^\s,;`'\")\uff0c\uff1b]*`?",
                                 r"`?(?<![\w.])/(?:[\w.-]+/){2,}[\w.-]*`?")]
START_GRACE = 600  # seconds a sent task may stay unconfirmed before the page flags it
REVIEW_GRACE = 3600  # seconds a delivery may wait for review before the page flags it
FILLER = re.compile(r"(?:,?\s*(?:nonce|worktree|assigned worktree|working directory|cwd)\s*(?=[,.;]|$))+", re.I)


def _plain(text, task_id):
    """Drop the task ID, digests, paths and markup from a sentence; keep what the task is about."""
    text = re.sub(r"\b" + re.escape(task_id) + r"\b", "", text).replace("**", "").replace("`", "")
    for pattern in NOISE:
        text = pattern.sub("", text)
    text = FILLER.sub("", text)
    text = re.sub(r"\(\s*\)|\[\s*\]|\uff08\s*\uff09", "", text)
    text = re.sub(r"\s*/\s*(?=[/,;\uff0c\uff1b\u3001]|$)|(?<=[/\u3001])\s*/", "", text)  # separators left by removals
    text = re.sub(r"\s+([,.;:\uff0c\uff1b])", r"\1", re.sub(r"\s{2,}", " ", text))
    text = re.sub(r"([,;\uff0c\uff1b\u3001])\s*[,;\uff0c\uff1b\u3001]+", r"\1", text)
    return re.sub(r"^[\s,.;:/\uff0c\uff1b\uff1a\u3001\u2014\u2013-]+|[\s,;:/\uff0c\uff1b\uff1a\u3001\u2014\u2013-]+$", "", text)


def workflow_text(value):
    """Short worker text for the page, with digests and absolute paths removed."""
    if not isinstance(value, str) or not value:
        return None
    for pattern in NOISE:
        value = pattern.sub("", value)
    return re.sub(r"\s{2,}", " ", value).strip()[:300] or None


def _worker_report(event):
    """The worker's own account from a stall report or a delivery receipt, as short page text."""
    value = (event.get("report") or {}).get("worker_report") or (event.get("receipt") or {}).get("worker_report")
    if not isinstance(value, dict):
        return None
    result = {key: workflow_text(value.get(key)) for key in ("outcome", "summary", "question", "error")}
    result["remaining"] = [text for text in (workflow_text(item) for item in value.get("remaining") or []) if text]
    return {key: item for key, item in result.items() if item}


def _delivery_folder(request):
    # A task spec often sits beside its deliverables, e.g. history/TASK-ID/TASK.md next to HANDOFF.md.
    binding = request.get("completion", {}).get("binding_artifact")
    binding = binding if isinstance(binding, str) else (binding or {}).get("path")
    if not binding:
        return None
    path = Path(binding)
    return str((path if path.is_absolute() else Path(request["cwd"]) / path).parent)


def _journal_entry(item):
    """Time, event and outcome only; producer hashes and raw payloads stay in the ledger."""
    data = item.get("data") or {}
    return {"at": item.get("at"), "kind": item.get("kind"), "outcome": data.get("outcome") if isinstance(data, dict) else None}


def task_summary(task_id, cwd, messages, delivery_folder=None):
    """Title and a short excerpt of what a task asks for; never raises."""
    candidates = [Path(m) for m in messages[:1] if m]
    for folder in (delivery_folder, cwd):
        if folder:
            candidates += [Path(folder) / "TASK.md", Path(folder) / "task.md"]
    texts = []
    for path in candidates:
        try:
            if path.is_file():
                with path.open("rb") as stream:
                    texts.append(stream.read(SUMMARY_READ).decode("utf-8", errors="replace"))
                break
        except OSError:
            continue
    texts += [m for m in messages[1:] if isinstance(m, str)]
    for text in texts:
        if text.lstrip().startswith(("{", "[")):
            continue  # machine-readable message; not a human description
        lines = [line.strip().lstrip("#").strip() for line in text.splitlines()]
        lines = [line for line in lines if line and not ROUTING.match(line) and not set(line) <= set("-=|*`")]
        if len(lines) == 1:
            # A one-paragraph dispatch message: its first sentence is the title.
            lines = [part for part in re.split(r"(?<=[.!?\u3002\uff01\uff1f])\s+", lines[0]) if part]
        title, body = "", []
        for line in lines:
            line = _plain(line, task_id)
            if not line:
                continue
            if not title:
                title = line
            else:
                body.append(line)
            if sum(map(len, body)) > 240:
                break
        if title:
            excerpt = " ".join(body)
            return {"title": title[:120], "excerpt": excerpt[:240] + ("..." if len(excerpt) > 240 else "")}
    return {"title": "", "excerpt": ""}


def summarize(state, task=None, stale_after=900, now=None):
    from workflow_scheduler import snapshot, _read_database
    if type(stale_after) not in (int, float) or not math.isfinite(stale_after) or stale_after <= 0:
        raise ValueError("stale_after must be positive")
    now = datetime.now(timezone.utc) if now is None else now
    raw = snapshot(state)
    with _read_database(state) as con:
        over_limit = {json.loads(row[0])["task_id"] for row in con.execute(
            "SELECT data FROM audit WHERE action='register_over_concurrency'")}
    rows = {}
    for item in raw["tasks"]:
        dispatch = (item.get("dispatch") or {}).get("status")
        observation = item.get("last_observation") or {}
        reports = [event["data"]["report"]["status"] for event in item["events"]]
        decisions = [review["verdict"] for review in item["reviews"]]
        warnings = []
        if item["task_id"] in over_limit and item["execution"] != "resolved":
            warnings.append("over_concurrency")  # Only while the task still holds a slot.
        age = None
        if observation.get("observed_at"):
            try:
                at = datetime.fromisoformat(observation["observed_at"].replace("Z", "+00:00"))
                if at.tzinfo is None: at = at.replace(tzinfo=timezone.utc)
                age = max(0, (now - at).total_seconds())
                if age > stale_after: warnings.append("observation_stale")
            except (TypeError, ValueError):
                warnings.append("invalid_observation_timestamp")
        else:
            warnings.append("no_monitor_observation")
        controller, reviewer = item["controller_role"], item["reviewer_role"]
        worker = item["worker"]["role"]
        if item["acceptance_valid"]:
            phase, role, action = "accepted", controller, "release_claim_or_advance"
        elif "accept" in decisions:
            phase, role, action = "evidence_changed", controller, "inspect_changed_evidence"
        elif any(value in ("reject", "repair") for value in decisions):
            phase, role, action = "review_blocked", controller, "plan_new_scoped_task"
        elif item["execution"] == "resolved":
            phase, role, action = "closed", controller, "retain_evidence"
        elif dispatch in ("reserved", "uncertain", "submitted"):
            phase, role, action = "execution_unconfirmed", controller, "inspect_execution_no_resend"
        elif "review_ready" in reports:
            phase, role, action = "awaiting_review", reviewer, "acknowledge_and_review"
        elif observation.get("status") in ("failed", "exited") or any(value in ("failed", "exited") for value in reports):
            phase, role, action = "failed", controller, "inspect_termination"
        elif observation.get("status") == "incomplete":
            phase, role, action = "needs_inspection", controller, "continue_or_close"
        elif observation.get("status") in ("adapter_error", "monitor_timeout", "blocked", "identity_changed", "unknown_status", "monitoring_stopped"):
            phase, role, action = "needs_inspection", controller, "inspect_monitor_and_worker"
        elif observation.get("status") == "review_ready":
            # A receipt was observed but no inbox event exists yet; do not call this healthy execution.
            phase, role, action = "awaiting_review", reviewer, "acknowledge_and_review"
        elif observation.get("status") and observation.get("status") not in (
                "working", "settling", "transient_error"):
            # An unrecognized status is unknown, not healthy. Keep the raw value in the record.
            phase, role, action = "needs_inspection", controller, "inspect_monitor_and_worker"
        else:
            phase, role, action = "executing", worker, "await_delivery"
        # A send that never starts, or a delivery nobody reviews, used to stay silent for hours.
        if phase == "execution_unconfirmed":
            sent = _at(((item.get("dispatch") or {}).get("data") or {}).get("submitted_at"))
            if sent and (now - sent).total_seconds() > START_GRACE:
                warnings.append("start_unconfirmed")
        if phase == "awaiting_review":
            ready = [_at(event["data"].get("created_at")) for event in item["events"]
                     if event["data"]["report"]["status"] == "review_ready" and event["status"] != "reviewed"]
            ready = [at for at in ready if at]
            if ready and (now - min(ready)).total_seconds() > REVIEW_GRACE:
                warnings.append("review_waiting")
        uncertain = [note for note in item["notifications"] if note.get("status") in ("reserved_no_blind_retry", "delivery_uncertain")]
        if uncertain:
            warnings.append("notification_uncertain_no_resend")
            if phase == "awaiting_review": role, action = controller, "inspect_notification_and_inbox"
        spec = item["worker"]["spec"]
        rows[item["task_id"]] = {"task_id": item["task_id"], "phase": phase, "worker_role": worker,
                                "harness": spec.get("harness", "unknown"), "adapter": spec["adapter"], "identity": spec["expected_identity"],
                                "next_role": role, "next_action": action, "observation_age_seconds": age,
                                "worker_heartbeat": "unavailable", "warnings": warnings,
                                "claim_held": item.get("claim_held", False), "dispatch": dispatch,
                                "review_verdicts": decisions}
    for run, dag in raw["dags"].items():
        for node, value in dag["nodes"].items():
            plan = dag["tasks"][node]
            task_id = plan["task_id"]
            if task_id not in rows:
                block = raw["scheduling_blocks"].get(task_id)
                phase = "scheduling_blocked" if block else value
                action = "resolve_scheduling_block" if block else ("tick" if value == "ready" else "inspect_dependencies")
                rows[task_id] = {"task_id": task_id, "phase": phase, "worker_role": plan["worker_role"],
                                 "harness": plan["harness"], "adapter": plan["adapter"], "identity": plan["identity"],
                                 "next_role": plan["controller_role"], "next_action": action,
                                 "observation_age_seconds": None, "worker_heartbeat": "unavailable", "warnings": [],
                                 "claim_held": False, "dispatch": None, "review_verdicts": []}
            rows[task_id].update(run=run, node=node, dag_state=value, dependencies=dag["dependencies"][node])
            if task_id in raw["scheduling_blocks"]:
                rows[task_id]["blocking_reason"] = raw["scheduling_blocks"][task_id]["reason"]
    if task and task not in rows:
        raise ValueError("unknown task")
    selected = [row for key, row in sorted(rows.items()) if task is None or key == task]
    from executor_visibility import overview
    import capability_policy
    return {"capability_tiers": capability_policy.summary(state), "read_only": True, "executor_overview": overview(state, raw["tasks"], task=task),
            "tasks": selected, "resource_capacities": raw["resources"],
            "claims": raw["claims"], "alerts": [{"task_id": row["task_id"], "warnings": row["warnings"]}
                                               for row in selected if row["warnings"]]}


def dashboard_details(state, summary=None):
    """Additional ledger details for the local UI, without writes or adapter calls."""
    from workflow_scheduler import _read_database, has_schema, snapshot
    summary = summarize(state) if summary is None else summary
    raw = snapshot(state)
    phases = {row["task_id"]: row["phase"] for row in summary["tasks"]}
    with _read_database(state) as con:
        config = json.loads(con.execute("SELECT value FROM meta WHERE key='config'").fetchone()[0])
        roles = {role: {"role": role, "bindings": [], "tasks": []} for role in config["roles"]}
        for row in con.execute("SELECT role,status,data FROM bindings WHERE status IN ('active','pending') "
                               "ORDER BY role,version"):
            data = json.loads(row["data"])
            spec = data["spec"]
            roles.setdefault(row["role"], {"role": row["role"], "bindings": [], "tasks": []})["bindings"].append({
                "status": row["status"], "mode": data["mode"], "harness": spec.get("harness", "unknown"),
                "adapter": spec["adapter"], "version": data["version"],
                "pane": spec.get("pane") if spec["adapter"] == "herdr" else None,
                "context_policy": data["context_policy"], "instance_id": data["instance_id"][:8],
                "bound_at": data.get("created_at"),
            })
        inbox = []
        for row in con.execute("SELECT id,task,role,status,data FROM events ORDER BY rowid DESC"):
            data = json.loads(row["data"])
            inbox.append({"event_id": row["id"][:12], "event": row["id"], "role": row["role"],
                          "task_id": row["task"], "status": row["status"],
                          "created_at": data.get("created_at"),
                          "report_status": (data.get("report") or {}).get("status"),
                          "cause": (data.get("report") or {}).get("cause"),
                          "worker_report": _worker_report(data),
                          "cause_evidence": workflow_text((data.get("report") or {}).get("evidence"))})
        for row in con.execute("SELECT id,worker,status,data FROM tasks WHERE status!='resolved' ORDER BY id"):
            data = json.loads(row["data"])
            for role in {row["worker"], data["controller"]["role"], data["request"]["reviewer"]["role"]}:
                if role in roles:
                    roles[role]["tasks"].append({"task_id": row["id"], "phase": phases.get(row["id"], row["status"])})
        cwd_by_task, sources, parents, beside = {}, {}, {}, {}
        for row in con.execute("SELECT id,data FROM tasks"):
            request = json.loads(row["data"])["request"]
            cwd_by_task[row["id"]] = request["cwd"]
            sources[row["id"]] = [request.get("taskbook_path")]
            parents[row["id"]] = request.get("parent_task")
            beside[row["id"]] = _delivery_folder(request)
        if has_schema(con):
            for row in con.execute("SELECT task,data FROM dispatches"):
                sources.setdefault(row["task"], []).append(json.loads(row["data"]).get("message"))
            for row in con.execute("SELECT data FROM dag_runs"):
                for node in json.loads(row["data"])["graph"]["nodes"]:
                    cwd_by_task.setdefault(node["request"]["task_id"], node["request"]["cwd"])
                    sources.setdefault(node["request"]["task_id"], []).append(node.get("message"))
    task_details = {}
    for item in raw["tasks"]:
        task_details[item["task_id"]] = {"cwd": item["cwd"], "journal": [_journal_entry(j) for j in item.get("journal", [])[-10:]],
                                         "parent_task": parents.get(item["task_id"])}
    for dag in raw["dags"].values():
        for name, plan in dag["tasks"].items():
            task_details.setdefault(plan["task_id"], {"cwd": cwd_by_task.get(plan["task_id"]), "journal": []})
    for task_id, detail in task_details.items():
        detail.update(task_summary(task_id, detail.get("cwd"), sources.get(task_id, []), beside.get(task_id)))
    return {"goal": config.get("goal", ""), "roles": list(roles.values()), "inbox": inbox,
            "verdicts": sorted(config.get("workflow", {}).get("transitions", {})),
            "dags": raw["dags"], "scheduling_blocks": raw["scheduling_blocks"], "task_details": task_details}


def _at(value):
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _spread(values):
    values = sorted(values)
    if not values:
        return {"count": 0, "median": None, "p90": None, "max": None}
    middle = len(values) // 2
    median = values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2
    return {"count": len(values), "median": round(median, 1),
            "p90": round(values[min(len(values) - 1, math.ceil(0.9 * len(values)) - 1)], 1), "max": round(values[-1], 1)}


STAGES = (("send_to_start", "dispatch_submitted", "dispatch_reconciled"),
          ("start_to_delivery", "dispatch_reconciled", "delivery_review_ready"),
          ("delivery_to_review", "delivery_review_ready", "review_"))


def workflow_metrics(state, days=14, now=None):
    """Stage durations (minutes), review outcomes, stalls and daily counts from the journal; read-only."""
    from workflow_scheduler import _read_database, has_schema
    now = datetime.now(timezone.utc) if now is None else now
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("days must be an integer from 1 to 365")
    with _read_database(state) as con:
        if not has_schema(con):
            return {"days": days, "stages": {}, "reviews": {}, "stalls": {}, "daily": [], "tasks": 0}
        rows = con.execute("SELECT task,at,kind,data FROM task_journal ORDER BY seq").fetchall()
    journals = {}
    for row in rows:
        journals.setdefault(row["task"], []).append((_at(row["at"]), row["kind"], row["data"]))
    durations = {name: [] for name, _, _ in STAGES}
    reviews, stalls, continued, daily = {}, {}, 0, {}
    start = (now - timedelta(days=days - 1)).date()
    for entries in journals.values():
        first = {}
        for at, kind, data in entries:
            if kind == "dispatch_reconciled" and '"outcome": "running"' not in data:
                continue
            key = "review_" if kind.startswith("review_") else kind
            first.setdefault(key, at)
            if kind.startswith("review_"):
                reviews[kind[7:]] = reviews.get(kind[7:], 0) + 1
                if at and at.date() >= start:
                    daily.setdefault(at.date().isoformat(), {"sent": 0, "reviewed": 0})["reviewed"] += 1
            elif kind in ("delivery_incomplete", "delivery_blocked", "delivery_adapter_error"):
                stalls[kind[9:]] = stalls.get(kind[9:], 0) + 1
            elif kind == "continue_submitted":
                continued += 1
            elif kind == "dispatch_submitted" and at and at.date() >= start:
                daily.setdefault(at.date().isoformat(), {"sent": 0, "reviewed": 0})["sent"] += 1
        for name, begin, end in STAGES:
            if first.get(begin) and first.get(end) and first[end] >= first[begin]:
                durations[name].append((first[end] - first[begin]).total_seconds() / 60)
    days_list = [(start + timedelta(days=offset)).isoformat() for offset in range(days)]
    total = sum(reviews.values())
    return {"days": days, "tasks": len(journals), "stages": {name: _spread(values) for name, values in durations.items()},
            "reviews": reviews, "repair_share": round(reviews.get("repair", 0) / total, 3) if total else None,
            "stalls": stalls, "continuations": continued,
            "daily": [dict(date=day, **daily.get(day, {"sent": 0, "reviewed": 0})) for day in days_list]}


HISTORY_DETAIL = ("outcome", "verdict", "cause", "status", "attempt", "error", "event_id")


def task_history(state, task):
    """One task's timeline and its follow-up chain, from the ledger only; read-only, never contacts agents."""
    from workflow_scheduler import _read_database, has_schema
    with _read_database(state) as con:
        rows = {row["id"]: (row["status"], json.loads(row["data"])["request"])
                for row in con.execute("SELECT id,status,data FROM tasks")}
        if task not in rows:
            raise ValueError("unknown task")
        chain, cursor, seen = [], task, set()
        while cursor in rows and cursor not in seen:
            seen.add(cursor)
            chain.insert(0, cursor)
            cursor = rows[cursor][1].get("parent_task")
        children = sorted(key for key, (_, request) in rows.items() if request.get("parent_task") == task)
        verdicts = {}
        for row in con.execute("SELECT e.task AS task, r.data AS data FROM reviews r JOIN events e ON r.event=e.id "
                               "ORDER BY e.rowid"):
            verdicts.setdefault(row["task"], []).append(json.loads(row["data"])["verdict"])
        timeline = []
        if has_schema(con):
            for row in con.execute("SELECT at,kind,actor,data FROM task_journal WHERE task=? ORDER BY seq", (task,)):
                data = json.loads(row["data"]) if row["data"] else {}
                report = data.get("report") if isinstance(data.get("report"), dict) else {}
                detail = {key: data.get(key, report.get(key)) for key in HISTORY_DETAIL}
                timeline.append({"at": row["at"], "kind": row["kind"],
                                 **{key: value for key, value in detail.items() if value not in (None, "")}})
        request = rows[task][1]
    title = task_summary(task, request.get("cwd"), [request.get("taskbook_path")], _delivery_folder(request))["title"]
    return {"task_id": task, "title": title, "execution": rows[task][0],
            "chain": [{"task_id": key, "verdicts": verdicts.get(key, []), "execution": rows[key][0]} for key in chain],
            "children": children, "timeline": timeline}


def format_history(history):
    lines = [history["task_id"] + (" - " + history["title"] if history["title"] else "") +
             " (" + history["execution"] + ")"]
    if len(history["chain"]) > 1:
        lines.append("Chain: " + " -> ".join(item["task_id"] + "[" + (",".join(item["verdicts"]) or "open") + "]"
                                             for item in history["chain"]))
    if history["children"]:
        lines.append("Follow-ups: " + ", ".join(history["children"]))
    for entry in history["timeline"]:
        extra = ", ".join(key + "=" + str(entry[key]) for key in HISTORY_DETAIL if key in entry)
        lines.append(str(entry["at"])[:19].replace("T", " ") + "  " + entry["kind"] + ("  " + extra if extra else ""))
    return "\n".join(lines)


def format_text(summary):
    lines = ["TASK | PHASE | HARNESS/ADAPTER/SESSION | NEXT ROLE/ACTION | OBSERVATION AGE"]
    for row in summary["tasks"]:
        identity = row["identity"]
        session = next((identity[key] for key in ("terminal", "session_id", "instance_id", "job_id") if identity.get(key)), "unknown")
        age = "unavailable" if row["observation_age_seconds"] is None else str(round(row["observation_age_seconds"])) + "s"
        lines.append(" | ".join((row["task_id"], row["phase"], row["harness"] + "/" + row["adapter"] + "/" + session,
                                  row["next_role"] + "/" + row["next_action"], age)))
        if row.get("run"):
            lines.append("  dag: " + row["run"] + "/" + row["node"] + " needs: " + (", ".join(row["dependencies"]) or "none"))
        lines.append("  dispatch: " + (row["dispatch"] or "none") + "; claim: " + ("held" if row["claim_held"] else "none") +
                     "; reviews: " + (", ".join(row["review_verdicts"]) or "none"))
        if row.get("blocking_reason"): lines.append("  reason: " + row["blocking_reason"])
        if row["warnings"]: lines.append("  warnings: " + ", ".join(row["warnings"]))
    for tier, keys in summary.get("capability_tiers", {}).items():
        lines.append("Capabilities " + tier + ": " + (", ".join(keys) or "-"))
    view = summary.get("executor_overview", {})
    for item in view.get("registered", []):
        lines.append("Executor: " + " | ".join(item.values()))
    for item in view.get("warnings", []):
        lines.append("Unregistered source: " + " | ".join(item.values()))
    capacities = summary["resource_capacities"]
    if capacities:
        used = {key: sum(claim["resources"].get(key, 0) for claim in summary["claims"]) for key in capacities}
        lines.append("Resources: " + ", ".join(key + " " + str(used[key]) + "/" + str(capacities[key]) for key in sorted(capacities)))
    for claim in summary["claims"]:
        held = ", ".join(key + "=" + str(value) for key, value in sorted(claim["resources"].items())) or "no resources"
        lines.append("Claim: " + claim["task_id"] + " (" + held + "; " + str(len(claim["workspaces"])) + " workspace paths)")
    lines.append("Worker heartbeat: unavailable. Observation age does not establish worker failure.")
    return "\n".join(lines)
