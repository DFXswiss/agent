# SUB-SHARED-ALL – contract changes

ADR-027 section 3. ADR-788 section 2 l (the owner's decision of 2026-12-08): the list of the subscriptions of other
owners the caller's sessions may use is never cut - what a session may be placed on is shown.

## API
- `GET /v1/me/subscriptions` (`api/subscriptions-list.response.json`): `shared` lists every such subscription (no
  longer at most 100; the schema's bound is that of `subscriptions.shared` of the device state, 10 000). The field
  `shared_truncated` is gone: the answer never cuts `shared`. A client ignores it from an older hub; the fixture
  `invalid/shared-truncated.json` refuses it, `valid/shared.json` no longer carries it, and
  `invalid/shared-truncated-not-boolean.json` was removed with the field.
- `GET /v1/me/subscriptions/summary` (`api/subscriptions-summary.response.json`): it counts every such subscription
  as well, so its subscriptions, parts and ranks hold at most 11 200 items (200 own records, 1000 token files, 10 000
  of other owners - the bound of `shared`; before: 1300 with 100 of other owners, SUB-SUMMARY).
