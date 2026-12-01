"""Windows caller provenance for an already bound local Herdr controller."""
import ctypes
import json
import os
from pathlib import Path
import subprocess


def ancestry():
    # Query only the calling process and its live ancestors. Do not collect argv.
    system = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetSystemDirectoryW(system, len(system)):
        raise ValueError("Windows system directory unavailable")
    exe = Path(system.value) / "WindowsPowerShell/v1.0/powershell.exe"
    script = """$ErrorActionPreference='Stop'
$n=CALLER
$rows=@()
while($n -gt 0 -and $rows.Count -lt 64){
 $p=Get-CimInstance Win32_Process -Filter "ProcessId=$n"
 if(!$p){break}
 $rows+=,@([long]$p.ProcessId,[long]$p.ParentProcessId,[long]$p.CreationDate.ToUniversalTime().Ticks)
 $n=$p.ParentProcessId
}
ConvertTo-Json -InputObject $rows -Compress"""
    return json.loads(subprocess.check_output(
        [str(exe), "-NoProfile", "-NonInteractive", "-Command", script.replace("CALLER", str(os.getpid()))],
        timeout=10, stderr=subprocess.DEVNULL))


def proves(caller, rows, foreground, shell):
    expected, youngest, seen, found = caller, None, set(), False
    for pid, parent, born in rows:
        if (any(type(v) is not int for v in (pid, parent, born)) or pid != expected
                or pid <= 0 or born <= 0 or pid in seen or (youngest is not None and born >= youngest)):
            return False
        if pid == shell:
            return found
        seen.add(pid)
        found |= pid in foreground
        expected, youngest = parent, born
    return False


def verify(spec):
    from monitor_task import identity_matches
    denied = "Cannot prove this Windows caller belongs to the registered Herdr agent."
    try:
        exe = Path(spec["executable"])
        session, pane, expected = spec["session"], spec["pane"], spec["expected_identity"]
        if not exe.is_absolute() or not session or not pane or not expected.get("terminal"):
            raise ValueError
        def read(*args):
            return json.loads(subprocess.check_output([str(exe), "--session", session, *args],
                              timeout=5, stderr=subprocess.DEVNULL))["result"]

        def snapshot():
            agent = read("agent", "get", pane)["agent"]
            info = read("pane", "process-info", "--pane", pane)["process_info"]
            actual = dict(kind=agent["agent"], terminal=agent["terminal_id"], pane=agent["pane_id"],
                          launch_cwd=agent["cwd"])
            for key in ("conversation_id", "branch_id"):
                if agent.get(key):
                    actual[key] = agent[key]
            if (actual["pane"] != pane or info["pane_id"] != pane or not identity_matches(actual, expected)
                    or any(os.environ[var] != agent.get(field) for var, field in (
                        ("HERDR_PANE_ID", "pane_id"), ("HERDR_TERMINAL_ID", "terminal_id"),
                        ("HERDR_WORKSPACE_ID", "workspace_id"), ("HERDR_TAB_ID", "tab_id"))
                        if var in os.environ)
                    or os.environ.get("HERDR_ENV", "1") != "1"):
                raise ValueError
            shell = info["shell_pid"]
            # Match the registered harness, not an unrelated sibling foreground tool.
            def stem(name):
                return Path(name).stem.casefold()
            foreground = frozenset(p["pid"] for p in info["foreground_processes"]
                                   if type(p.get("pid")) is int and p["pid"] > 0
                                   and stem(p.get("name") or "") == stem(actual["kind"]))
            if (type(shell) is not int or shell <= 0 or len(foreground) != 1
                    or shell in foreground):
                raise ValueError
            return actual, shell, foreground

        first = snapshot()
        rows = ancestry()
        if snapshot() != first or not proves(os.getpid(), rows, first[2], first[1]):
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        raise ValueError(denied) from None
