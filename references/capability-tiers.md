# Project capability tiers

An Owner can put a JSON object named `capability-tiers.json` in the AWO
project state directory. Omitted keys are resident so existing states keep
their behavior. For example:

```json
{"cli.claude":"on_demand","knowledge.pdf":"resident","notify.external":"disabled"}
```

Use `awo_app.py capabilities --state STATE` for the resident catalog, or
`awo_project.py discover-cli --state STATE` for project-aware CLI discovery.
Status and the dashboard show all policy categories for inspection. These
are policy settings, not proof of installation, a running client or a grant.

A nonresident capability is omitted from default discovery. Disabled calls
are refused. To authorize one explicit on-demand invocation, use:

```text
awo_project.py confirm-capability --state STATE --project-root PROJECT --owner-token-file OWNER_FILE --task TASK --confirm-once cli.claude --approval-id DECISION_ID
```

Each confirmation is scoped to the local project state, task and capability.
It expires after five minutes if unused. Repeating the same decision ID does
not refresh it. An invocation consumes its confirmations before execution,
even if the operation fails. Existing role, identity and material read
permissions are still required. Protect the state directory and credential
file outside worker-writable workspaces. A standalone machine-level CLI scan
without a project state is not a project inventory.
