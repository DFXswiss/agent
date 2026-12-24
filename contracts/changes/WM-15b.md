# WM-15b – Work management: the rules on the task page

Additive contract change (ADR-027 section 3) of work package WM-15b of ADR-906 (sections 8 and 10), the task side of the web client of WM-14.
The package adds no hub route, field, event kind, audit action or table: the web client calls the routes of `contracts/changes/WM-14.md` (`GET /v1/tasks/{task}/rule-runs`, `GET /v1/tasks/{task}/offers` and `POST /v1/tasks/{task}/offers/{offer}/answer`).

- `enums/ui-views.json`: the route `/o/:org/t/:task/rule-runs` of the web (the full list of the runs of the rules on a task, a route of the feature `work_management`) is reported like the other sub-pages of the task page, listed after `/o/:org/t/:task/worklogs`.

An older hub reports such a view as any route it does not know.
No guest, runner or MCP contract changes: the guest version stays.
