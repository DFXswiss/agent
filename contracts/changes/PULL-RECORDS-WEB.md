# PULL-RECORDS-WEB – The full to-do list of a task in the web client

Additive contract change (ADR-027 section 3) of the web side of the pull request records (`docs/platform/pull-request-records.md`, "The to-do list of a task").
The change adds no route of the hub, field, event kind, operation type, audit action or table: the web client calls the to-do routes of DFXswiss/agent#2291.

- `enums/ui-views.json`: the route `/o/:org/t/:task/todos` of the web (the full to-do list of a task, a route of the feature `task_todos`) is reported like the other sub-pages of the task page, listed after `/o/:org/t/:task/worklogs`.

An older hub reports such a view as any route it does not know.
No guest, runner or MCP contract changes: the guest version stays.
