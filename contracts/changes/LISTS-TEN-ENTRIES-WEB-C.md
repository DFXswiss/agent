# LISTS-TEN-ENTRIES-WEB-C – The list pages of the administration, the account and the settings

Additive contract change (ADR-027 section 3) of the web client's lists of ten entries (`docs/platform/spec/06-web.md` section 12.3c C3).
The new parameters and fields of the API are described in `LISTS-SUBSCRIPTIONS.md` and `LISTS-ADMIN.md`.
No event kind, operation type, audit action or table is added.

- `enums/ui-views.json`: the new list pages are reported under the view of the page they belong to: `members`, `devices`, `workgroups`, `wg-settings`, `costs.person`, `platform-invites`, the settings, the subscriptions, the billing and the fleet.
  No view is added, only patterns of routes.

An older hub reports such a page as any route it does not know.
No guest, runner or MCP contract changes: the guest version stays.
