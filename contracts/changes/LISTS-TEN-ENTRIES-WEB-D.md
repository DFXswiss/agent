# LISTS-TEN-ENTRIES-WEB-D – The last list pages: linked pull requests, own checks and GitHub accounts

Additive contract change (ADR-027 section 3) of the web client's lists of ten entries (`docs/platform/spec/06-web.md` section 12.3c C3).
The change adds no route of the API, field, event kind, operation type, audit action or table.

- `enums/ui-views.json`: the list pages `/o/:org/t/:task/pulls/linked`, `/o/:org/t/:task/ci` and `/o/:org/t/:task/ci/checks` are reported as `other`, like the other sub-pages of the task page.
  `/o/:org/github/all` is reported as `github` and `/settings/connections/github` as `settings`.

An older hub reports such a page as any route it does not know.
No guest, runner or MCP contract changes: the guest version stays.
