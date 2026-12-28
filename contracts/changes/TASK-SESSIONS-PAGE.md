# TASK-SESSIONS-PAGE – The list page of the sessions of a task

Additive contract change (ADR-027 section 3) of the web client's lists of ten entries (`docs/platform/spec/06-web.md` section 12.3c C3).
The change adds no route of the API, field, event kind, operation type, audit action or table.

- `enums/ui-views.json`: every session of a task (`/o/:org/t/:task/sessions`) is reported as `other`, like the other sub-pages of the task page.

An older hub reports such a view as any route it does not know.
No guest, runner or MCP contract changes: the guest version stays.
