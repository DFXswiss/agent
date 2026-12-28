# LISTS-TEN-ENTRIES-WEB – The list pages of a task, of a whiteboard entry, of the muted users and of a released task

Additive contract change (ADR-027 section 3) of the web client's lists of ten entries (`docs/platform/spec/06-web.md` section 12.3c C3).
The change adds no route of the API, field, event kind, operation type, audit action or table.

- `enums/ui-views.json`: the list pages of a task (`/o/:org/t/:task/links` to `/o/:org/t/:task/whiteboard/:entry/history`), the versions of a whiteboard entry of an organization and of a workgroup, and `/community/mutes` are reported as `other`, like the other sub-pages of the task page, listed after `/o/:org/t/:task/pulls`.
  So are the two list pages of a task released to support, `/support/:org/:wg/:task/sessions/:session/files` and `/support/:org/:wg/:task/operations/:operation/result`, listed after `/support/:org/:wg/:task`.

An older hub reports such a view as any route it does not know.
No guest, runner or MCP contract changes: the guest version stays.
