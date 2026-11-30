# Local task artifacts and cleanup

New project-entry plans create a directory inside the private run root:
`runs/<project>/<YYYYMMDD>_<task>/`. It contains `scratch/` for disposable
files, `delivery/` for the frozen request's receipt-bound delivery, and
`manifest.json` for the host's inventory (relative names and sizes, no
contents). Workers and reviewers inherit TEMP, TMP, TMPDIR and AWO_SCRATCH_DIR.
A project does not need to change its prompts. Previously prepared plans keep
their original layout.

After an accepted run, the host mirrors ledger-sealed delivery files in
`archive/` by SHA-256 and reclaims scratch. The ledger and the original
evidence files stay in place. Neither the archive nor the delivery is a GC
target. For other settled, reviewed runs, scratch becomes eligible after
seven days. Host scan records in `process/` expire after 30 days, or least
recently used first above 500 MiB per run. Recovery journals, review notes,
unmerged source, and user worktrees are never treated as disposable records.

Preview one prepared plan, or explicitly apply the same policy:

~~~text
python scripts/awo_project.py gc --plan RUN/plan.json --dry-run
python scripts/awo_project.py gc --plan RUN/plan.json --apply
~~~

Omitting both switches previews only. Apply uses the execution lock.
Unsettled or unrecognized attempts remain protected even after the TTL.
Git pruning only processes stale worktree registrations in the host-owned
clone; it does not delete checked-out worktrees. GC reports logical byte
counts, not guaranteed free disk space. Keep the private run root under host
control; never point it at a shared, untrusted directory.
