# VAULT-WORKGROUPS-PAGE – The list page of the workgroups one item of the agent vault may be used in

Additive contract change (ADR-027 section 3) of the web client's lists of ten entries (`docs/platform/spec/06-web.md` sections 8.5 and 12.3c C3).
The change adds no route of the API, field, event kind, operation type, audit action or table.

- `enums/ui-views.json`: `/settings/connections/vault/workgroups` is reported as `settings`, like the vault's page above it.

An older hub reports such a view as any route it does not know.
No guest, runner or MCP contract changes: the guest version stays.
