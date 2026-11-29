# Executor overview

Run workflow_control.py or workflow_scheduler.py with the local state and
the status command. The JSON executor_overview and the dashboard show the
same registered workers and a separate list of unregistered sources.

A bound worker has a role binding. An ephemeral worker is registered before
its controlled, single-use job starts. Neither a filename nor the presence
of a process creates a binding. Roles not in the standard vocabulary,
custom client names, directories, terminal locators and event IDs use local
aliases in the overview. A matching native job receipt can also supply a PID.
A live PID alone cannot prove that the original process is still running.

For an active terminal binding, the overview can list agents through the
installed Herdr executable and compare its identity with the frozen binding.
A missing pane is offline; a different occupant is pane_reused; inability
to query is not_probed. No prompt, label, focus or authentication operation
is issued. Other sessions outside the registered terminal service are not
enumerated. A generic command adapter's status command is never run by this
view.

Check-in and undeclared HANDOFF.md or RESULT.md files are discovered only
at the top level of registered working or delivery directories. The view
does not open them. An unbound terminal in the same directory is a warning,
not proof that it created any particular file. Inspect it locally; if the
work should count, register the intended worker and collect a new verified
delivery for the task. Ignoring a warning does not approve the material.

New accept decisions require the monitor's matching task, nonce and worker
identity in the delivery receipt. This is local workflow provenance, not a
signature by the author of individual bytes in a shared directory. An old
sealed review is not rewritten; an old pending delivery without this proof
needs a new verified attempt before acceptance.
