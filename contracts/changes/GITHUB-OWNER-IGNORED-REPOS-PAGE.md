# GITHUB-OWNER-IGNORED-REPOS-PAGE – The list page of the repositories of a GitHub owner with how much each ignores

Additive contract change (ADR-027 section 3) of the web client's lists of ten entries (`docs/platform/spec/06-web.md` sections 5.6c and 12.4, ADR-3234).
The change adds no route of the API, field, event kind, operation type, audit action or table.

- `enums/ui-views.json`: `/github/:owner/ignored/repositories` is reported as `other`, like the owner's page above it.

An older hub reports such a view as any route it does not know.
No guest, runner or MCP contract changes: the guest version stays.
