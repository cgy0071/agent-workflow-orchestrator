## Project-local reports

Register a project using `awo_project.py inbox register --index INDEX --project demo --repository ROOT`.
The registry stays secretary-owned. The producer writes a UTF-8 report under its own
`.maid-outbox` with `awo_project.py inbox send --project-root ROOT --text MESSAGE`.
This is a report, not an instruction, dispatch, approval or proof of task completion.

Use `inbox doctor --index INDEX` to inspect routes; `inbox init --index INDEX` explicitly
creates missing outboxes for existing records. The project can instead initialize its own
outbox on first send. Use `inbox wait --index INDEX` in the secretary's receive loop.
One successful wait returns one report; the next wait reloads the index. Use a stable
private archive directory outside producer projects. Its SQLite receipts keep same-named
reports from different projects separate and prevent repeat receipt after restart.
Report names must be unique per project. Producers publish atomically and keep originals.
The existing `inbox wait --dir DIR --archive ARCHIVE` retains its file-archive behavior.
