"""Command/Receipt bridge for native CLI jobs. No Herdr dependency or session guessing."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
from artifact_lifecycle import child_env
import subprocess
import sys
import uuid

from monitor_task import read_json, save_json
from native_events import extract
from process_util import pid_alive
import run_job
from native_events import (CLAUDE_DS_MODEL, CLAUDE_DEFAULT_TOOL_TURNS, valid_tool_turns,
                           CLAUDE_TOOL_PROFILES)
from workflow_evidence import task_key


def cli_prefix(executable):
    path = Path(executable).resolve()
    if path.suffix.lower() == ".ps1":
        # PowerShell launchers are not executable argv entries under shell=False.
        # Resolve the npm wrapper's native binary and invoke it directly.
        text = path.read_text(encoding="utf-8", errors="replace")
        marker = 'node_modules/@anthropic-ai/claude-code/bin/claude.exe'
        if marker not in text:
            raise ValueError("unverified PowerShell Claude launcher")
        native = path.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if not native.is_file():
            raise ValueError("Claude native executable is missing")
        return [str(native.resolve())]
    if path.suffix.lower() in (".cmd", ".bat"):
        # Avoid cmd.exe reinterpretation of prompts. Resolve the inspected Node
        # launchers and continue with an argv array, never shell=True.
        candidates = [path.parent / "pi-launcher.js", path.parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"]
        omp = path.parent / "node_modules" / "@oh-my-pi" / "pi-coding-agent" / "dist" / "cli.js"
        if omp.is_file():
            bun = shutil.which("bun")
            if not bun: raise ValueError("OMP Windows launcher requires Bun")
            return [bun, str(omp)]
        script = next((item for item in candidates if item.is_file()), None)
        node = shutil.which("node")
        if not script or not node: raise ValueError("unverified Windows native launcher")
        return [node, str(script)]
    return [str(path)]


def selection(harness, provider=None, model=None):
    if harness == "claude":
        if provider is not None or model != CLAUDE_DS_MODEL:
            raise ValueError("Claude execution requires the pinned Kedaya DeepSeek Flash model")
        return {"provider": None, "model": CLAUDE_DS_MODEL}
    if harness not in ("pi", "omp") and (provider is not None or model is not None):
        raise ValueError("provider/model overrides currently require Pi or OMP; Claude is DS-only")
    for value in (provider, model):
        if value is not None and (not isinstance(value, str) or not value.strip() or value.startswith("-")
                                  or any(ord(char) < 32 for char in value)):
            raise ValueError("provider/model must be nonempty CLI values")
    if provider is not None and model is None:
        raise ValueError("--provider requires --model")
    return {"provider": provider, "model": model}


def omp_version(executable):
    checked = subprocess.run(cli_prefix(executable) + ["--version"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=15)
    if checked.returncode or not checked.stdout.strip().startswith("omp/"):
        raise ValueError("executable did not identify as OMP")
    return checked.stdout.strip()


def initialize(directory, harness, executable, mode="one-shot", timeout=45, provider=None, model=None,
               launch_cwd=None, tool_profile=None, max_tool_turns=None):
    if harness not in ("codex", "pi", "omp", "claude") or mode not in ("one-shot", "session") or (harness in ("omp", "claude") and mode != "one-shot"):
        raise ValueError("unsupported native harness or execution mode")
    from monitor_task import number
    number(timeout, "native test timeout", maximum=3600)
    requested = selection(harness, provider, model)
    if harness == "claude":
        if max_tool_turns is None:
            max_tool_turns = CLAUDE_DEFAULT_TOOL_TURNS
        if not valid_tool_turns(max_tool_turns):
            raise ValueError("Claude max_tool_turns must be 1..64")
        if tool_profile not in CLAUDE_TOOL_PROFILES:
            raise ValueError("Claude requires an explicit project_worker or review_only tool profile")
    elif tool_profile is not None or max_tool_turns is not None:
        raise ValueError("tool_profile is only supported for Claude")
    version = omp_version(executable) if harness == "omp" else None
    root = Path(directory).resolve()
    if launch_cwd is None:
        declared = str(root)
    else:
        # A Git source workspace is provisioned after the queue freezes this
        # identity, so the declared execution directory must be allowed to be
        # absent here while the bridge's own state root remains separate.
        if not isinstance(launch_cwd, str) or not Path(launch_cwd).is_absolute():
            raise ValueError("launch_cwd must be an absolute path")
        declared = str(Path(launch_cwd).resolve())
    root.mkdir(parents=True, exist_ok=False)
    identity = {"kind": harness, "terminal": "native-bridge-" + uuid.uuid4().hex, "launch_cwd": declared}
    config = {"harness": harness, "executable": str(Path(executable).resolve()), "mode": mode,
              "timeout_seconds": timeout, "identity": identity, "native_session_id": None,
              "harness_version": version, **requested,
              **({"tool_profile": tool_profile, "max_tool_turns": max_tool_turns} if tool_profile is not None else {})}
    save_json(root / "config.json", config)
    script = str(Path(__file__).resolve())
    base = [sys.executable, "-B", script, "--worker", str(root)]
    return {"adapter": "command", "harness": harness, "expected_identity": identity,
            "executor_type": "ephemeral" if mode == "one-shot" else "bound",
            "model": requested.get("model"), "tool_profile": tool_profile,
            **({"max_tool_turns": max_tool_turns} if harness == "claude" else {}),
            "harness_version": version,
            "status_argv": base + ["status"], "identity_argv": base + ["status"],
            "output_argv": base + ["output"], "prompt_argv": base + ["send", "--message", "{message}"]}


def status(directory):
    root = Path(directory)
    config = read_json(root / "config.json")
    active = read_json(root / "active.json") if (root / "active.json").exists() else None
    result = {"identity": config["identity"], "status": "idle", "completion_seq": 0,
              "execution_semantics": config["mode"], "identity_origin": "bridge",
              "native_session_id": config.get("native_session_id"),
              "harness_version": config.get("harness_version")}
    if active:
        result.update(task_id=active["task_id"], nonce=active["nonce"], completion_seq=active["baseline"])
        job = Path(active["directory"])
        receipt = read_json(job / "receipt" / "status.json") if (job / "receipt" / "status.json").exists() else {}
        result.update(status="working", execution_started=bool(receipt.get("pid")), receipt_status=receipt.get("status"),
                      receipt_path=str(job / "receipt" / "status.json"), output_path=str(job / "receipt" / "output.log"),
                      stderr_path=str(job / "receipt" / "stderr.log"))
        # Check liveness before the outcome: the runner writes outcome.json and then exits, so a runner seen as
        # exited either left its outcome already or never will. The reverse order misreads a finishing job.
        runner = active.get("runner_pid")
        dead = type(runner) is int and runner > 0 and pid_alive(runner) is False
        if (job / "outcome.json").exists():
            outcome = read_json(job / "outcome.json")
            result.update(status="idle" if outcome["status"] == "done" else outcome["status"],
                          completion_seq=active["baseline"] + (1 if outcome["status"] == "done" else 0),
                          native_session_id=outcome.get("native_session_id"))
        elif dead:
            result.update(status="exited", exit_reason="runner_gone", job_directory=str(job))
    return result


def argv_for(config, payload, root):
    executable = config.get("argv_prefix") or cli_prefix(config["executable"])
    if config["harness"] == "claude":
        if config["mode"] != "one-shot": raise ValueError("Claude session reuse is not verified")
        selected = selection("claude", config.get("provider"), config.get("model"))
        profile = config.get("tool_profile")
        if profile not in CLAUDE_TOOL_PROFILES:
            raise ValueError("Claude tool profile is missing or unsupported")
        steps = config.get("max_tool_turns")
        if not valid_tool_turns(steps):
            raise ValueError("Claude job lacks a frozen max_tool_turns; prepare a new plan")
        tools = ",".join(CLAUDE_TOOL_PROFILES[profile])
        permission_mode = "acceptEdits" if profile == "project_worker" else "dontAsk"
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Claude invocation requires a nonempty prompt")
        return executable + ["--bare", "--restricted", "--print", "--model", selected["model"], "--output-format", "json",
                             "--tools", tools, "--strict-mcp-config", "--disable-slash-commands",
                             "--no-session-persistence", "--permission-mode", permission_mode,
                             "--max-turns", str(steps), prompt]
    if config["harness"] == "omp":
        if config["mode"] != "one-shot": raise ValueError("OMP session reuse is not verified")
        cwd = Path(payload["cwd"])
        if not cwd.is_absolute() or not cwd.is_dir(): raise ValueError("OMP requires an existing absolute cwd")
        argv = executable + ["--print", "--mode", "json", "--cwd", str(cwd.resolve()), "--no-session",
                             "--auto-approve", "--tools=read,bash,edit,write,grep,glob",
                             "--no-extensions", "--no-skills", "--no-rules"]
        for key, value in selection("omp", config.get("provider"), config.get("model")).items():
            if value is not None: argv += ["--" + key, value]
        return argv + [payload["prompt"]]
    if config["harness"] == "codex":
        sandbox = payload.get("sandbox", "read-only")
        if sandbox not in ("read-only", "workspace-write"):
            raise ValueError("Codex sandbox must be read-only or workspace-write")
        if sandbox == "workspace-write" and config["mode"] == "session" and not (
                payload.get("keep_session_for_view") is True and not config.get("native_session_id")
                and not payload.get("frozen_evidence") and "kb_context" not in config):
            raise ValueError("Codex workspace-write execution requires one-shot mode")
        if config["mode"] == "session" and config.get("native_session_id"):
            return executable + ["exec", "resume", config["native_session_id"], "--json", "--skip-git-repo-check", payload["prompt"]]
        argv = executable + ["exec", "--json", "--sandbox", sandbox, "--skip-git-repo-check"]
        if config["mode"] == "one-shot": argv.append("--ephemeral")
        return argv + [payload["prompt"]]
    argv = executable + ["--print", "--mode", "json", "--no-tools", "--no-extensions", "--no-mcp",
            "--no-skills", "--no-prompt-templates", "--no-context-files", "--offline"]
    for key, value in selection("pi", config.get("provider"), config.get("model")).items():
        if value is not None: argv += ["--" + key, value]
    if config["mode"] == "one-shot": argv.append("--no-session")
    elif config.get("native_session_id"):
        # Pi groups --session-id lookups by cwd, and each task has its own cwd.
        # Resume by the exact session file instead of silently starting empty.
        argv += ["--session", str(pi_session_file(root, config["native_session_id"]))]
    else:
        session = str(uuid.UUID(hex=config["identity"]["terminal"].removeprefix("native-bridge-")))
        argv += ["--session-dir", str(Path(root) / "sessions"), "--session-id", session]
    return argv + [payload["prompt"]]


def pi_session_file(root, session):
    matches = sorted((Path(root) / "sessions").glob("*_" + session + ".jsonl"))
    if len(matches) != 1:
        raise ValueError("Pi session " + session + " needs exactly one session file; found " + str(len(matches)))
    return matches[0].resolve()


def send(directory, payload):
    root = Path(directory).resolve()
    for key in ("task_id", "nonce", "cwd", "prompt"):
        if not isinstance(payload.get(key), str) or not payload[key].strip(): raise ValueError("missing " + key)
    if payload.get("authorization", {}).get("source") is None:
        raise ValueError("native job needs explicit authorization source")
    execution = payload.get("execution_cwd")
    if execution is not None:
        if not isinstance(execution, str) or not Path(execution).is_absolute():
            raise ValueError("execution_cwd must be an absolute path")
        if not Path(execution).resolve().is_dir():
            raise ValueError("execution_cwd must be an existing directory")
    sandbox = payload.get("sandbox")
    if sandbox is not None and sandbox not in ("read-only", "workspace-write"):
        raise ValueError("sandbox must be read-only or workspace-write")
    if sandbox == "workspace-write" and execution is None:
        raise ValueError("workspace-write execution requires an explicit execution_cwd")
    lock = root / "send.lock"
    try:
        with lock.open("x", encoding="ascii") as stream:
            json.dump({"pid": os.getpid(), "created_at": datetime.now(timezone.utc).isoformat()}, stream)
    except FileExistsError:
        owner = lock_pid(lock)
        if owner and pid_alive(owner) is False:
            raise ValueError("send lock left by exited process " + str(owner) +
                             "; use release-lock to inspect and clear it") from None
        raise ValueError("another send is in progress or its lock cannot be verified") from None
    try:
        if (root.parent / "handoff" / "reservation.json").exists():
            raise ValueError("Previous writer retired by handoff")
        current = status(root)
        if current["status"] != "idle": raise ValueError("native worker still occupied or uncertain")
        config = read_json(root / "config.json")
        if payload.get("sandbox") == "workspace-write" and not (
                config["harness"] == "codex" or
                (config["harness"] == "claude" and config.get("tool_profile") == "project_worker")):
            raise ValueError("workspace-write execution requires Codex or the bounded Claude project_worker profile")
        if config["harness"] == "omp" and omp_version(config["executable"]) != config.get("harness_version"):
            raise ValueError("OMP version changed since worker initialization")
        if config["harness"] == "claude":
            selection("claude", config.get("provider"), config.get("model"))
        argv = argv_for(config, payload, root)
        resumed = None
        if payload.get("linked_rework") is True:
            from task_rework import native_resume
            resumed = native_resume(root, config, payload)
            if resumed:
                executable = config.get("argv_prefix") or cli_prefix(config["executable"])
                argv = executable + ["exec", "--cd", execution, "--sandbox", "workspace-write",
                                     "resume", "--json", "--skip-git-repo-check", resumed,
                                     payload["prompt"]]
        directory = root / "jobs" / task_key(payload)
        directory.mkdir(parents=True, exist_ok=False)
        job = dict(payload, argv=argv, identity=config["identity"],
                   **({"expected_rework_session": resumed} if resumed else {}),
                   output_dir=str(directory / "receipt"), timeout_seconds=config["timeout_seconds"],
                   harness_version=config.get("harness_version"),
                   completion_contract={"type": "native_turn", "harness": config["harness"],
                       **({"expected_model": CLAUDE_DS_MODEL,
                           "max_tool_turns": config["max_tool_turns"],
                           "tool_profile": config["tool_profile"]}
                          if config["harness"] == "claude" else {})})
        if "kb_context" in config:
            job["kb_context_required"] = True
        save_json(directory / "job.json", job)
        save_json(root / "active.json", {"task_id": payload["task_id"], "nonce": payload["nonce"],
                                       "directory": str(directory), "baseline": current["completion_seq"]})
        with (directory / "runner.log").open("wb") as log:
            proc = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "--worker", str(root),
                                     "run", "--job", str(directory / "job.json")], stdout=log, stderr=log, env=child_env(),
                                    creationflags=0x08000000 if os.name == "nt" else 0)
        save_json(root / "active.json", {"task_id": payload["task_id"], "nonce": payload["nonce"],
                                       "directory": str(directory), "baseline": current["completion_seq"],
                                       "runner_pid": proc.pid})
        return {"status": "submitted", "runner_pid": proc.pid}
    finally:
        lock.unlink(missing_ok=True)


def lock_pid(path):
    try:
        raw = path.read_text(encoding="ascii").strip()
        value = json.loads(raw)
        pid = value.get("pid") if isinstance(value, dict) else value
        return pid if type(pid) is int and pid > 0 else None
    except (OSError, ValueError, UnicodeError):
        return None


def checked_reason(reason):
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValueError("reason must contain 1 to 500 characters")
    return reason.strip()


def release_lock(directory, reason):
    checked_reason(reason)
    lock = Path(directory).resolve() / "send.lock"
    if not lock.is_file():
        raise ValueError("send lock does not exist")
    pid = lock_pid(lock)
    if pid is None or pid_alive(pid) is not False:
        raise ValueError("send lock owner is still alive or cannot be confirmed exited")
    lock.unlink()
    return {"status": "lock_released", "pid": pid}


def release(directory, reason):
    reason = checked_reason(reason)
    root = Path(directory).resolve()
    if (root / "send.lock").exists():
        raise ValueError("send lock is present; inspect it before releasing the active job")
    active_path = root / "active.json"
    if not active_path.is_file():
        raise ValueError("no active native job")
    active = read_json(active_path)
    job = Path(active["directory"]).resolve()
    if not job.is_relative_to(root / "jobs"):
        raise ValueError("active job directory is outside the native worker")
    outcome = job / "outcome.json"
    pid = active.get("runner_pid")
    if not outcome.is_file() and not (type(pid) is int and pid > 0 and pid_alive(pid) is False):
        raise ValueError("active job has no outcome and runner exit is not confirmed")
    released = job / "released.json"
    if released.exists():
        raise ValueError("released record already exists")
    current = status(root)
    active_path.rename(released)
    save_json(released, dict(active, release_reason=reason,
                             released_at=datetime.now(timezone.utc).isoformat(),
                             released_status=current["status"]))
    return {"status": "released", "job_directory": str(job)}


def run(directory, job_path):
    root, job = Path(directory), read_json(job_path)
    if (root.parent / "handoff" / "reservation.json").exists():
        raise ValueError("Previous writer retired by handoff")
    config = read_json(root / "config.json")
    target = Path(job_path).parent
    try:
        if "kb_context" in config or job.get("kb_context_required"):
            from kb_executor_context import prepare
            prompt, measurement = prepare(config, job)
            job = dict(job, argv=argv_for(config, dict(job, prompt=prompt), root))
            save_json(target / "kb-context-receipt.json", measurement)
        evidence = None
        if job.get("frozen_evidence"):
            from evidence_confirmation import delivery
            if "kb_context" in config or job.get("kb_context_required"):
                raise ValueError("Ambiguous evidence routes")
            try:
                prompt, evidence = delivery(root, job)
            except Exception as exc:
                raise PermissionError("Frozen evidence unavailable; fresh authorization or review required") from exc
            job = dict(job, argv=argv_for(config, dict(job, prompt=prompt), root), redact_argv=True)
        receipt = run_job.run(job)
        if evidence and receipt.get("status") == "done":
            save_json(target / "task-evidence-receipt.json", evidence)
        turn = receipt.get("native_turn", {})
        if turn.get("status") != "completed":
            raise ValueError(turn.get("error", "native turn did not complete"))
        text, session = turn["text"], turn["native_session_id"]
        if job.get("expected_rework_session") and session != job["expected_rework_session"]:
            raise ValueError("Rework receipt belongs to a different native session")
        if config["harness"] == "omp" and receipt["status"] != "done":
            raise ValueError("OMP output is not accepted without a clean process exit")
        # Preserve a completed answer even when process cleanup remains blocked.
        # The blocked outcome below still prevents review/continuation/reuse.
        output = Path(job["cwd"])
        (output / "RESULT.md").write_text(text + "\n", encoding="utf-8")
        binding = job["task_id"] + " " + job["nonce"] + "\n" + job.get("marker", "") + "\n"
        (output / "HANDOFF.md").write_text(binding, encoding="utf-8")
        if receipt["status"] != "done":
            raise ValueError("native turn completed; process termination still requires inspection")
        if config["mode"] == "session":
            if not session: raise ValueError("session mode requires a native session identifier")
            config["native_session_id"] = session
            save_json(root / "config.json", config)
        outcome = {"status": "done", "native_session_id": session, "execution_semantics": config["mode"],
                   "turn_status": turn["status"], "process_status": receipt["process_status"],
                   "execution_cwd": receipt.get("execution_cwd")}
    except Exception as exc:
        receipt_file = target / "receipt" / "status.json"
        saved = read_json(receipt_file) if receipt_file.exists() else {}
        outcome = {"status": "blocked" if saved.get("status") == "blocked" or (job.get("frozen_evidence") and isinstance(exc, PermissionError)) else "failed", "error": str(exc),
                   "execution_semantics": config["mode"], "turn_status": saved.get("native_turn", {}).get("status", "unverified"),
                   "process_status": saved.get("process_status", "unverified")}
    save_json(target / "outcome.json", outcome)
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status"); sub.add_parser("output")
    submit = sub.add_parser("send"); submit.add_argument("--message", required=True)
    execute = sub.add_parser("run"); execute.add_argument("--job", required=True)
    unlock = sub.add_parser("release-lock"); unlock.add_argument("--reason", required=True)
    free = sub.add_parser("release"); free.add_argument("--reason", required=True)
    args = parser.parse_args()
    if args.command == "status": result = status(args.worker)
    elif args.command == "send": result = send(args.worker, json.loads(args.message))
    elif args.command == "run": result = run(args.worker, args.job)
    elif args.command == "release-lock": result = release_lock(args.worker, args.reason)
    elif args.command == "release": result = release(args.worker, args.reason)
    else:
        active = read_json(Path(args.worker) / "active.json")
        print((Path(active["directory"]) / "receipt" / "output.log").read_text(encoding="utf-8", errors="replace"))
        return
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
