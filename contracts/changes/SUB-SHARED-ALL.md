# SUB-SHARED-ALL – contract changes

ADR-027 section 3.
ADR-788 section 2 l (the owner's decision of 2026-12-08): the list of the subscriptions of other
owners the caller's sessions may use is never cut - what a session may be placed on is shown.

## API
- `GET /v1/me/subscriptions` (`api/subscriptions-list.response.json`): `shared` lists every such subscription (no
  longer at most 100).
  It is complete by design like the membership of an organization; the schema's bound, 5000, is
  the most one answer holds within the 8 MiB the signed clients accept (`agent_hub.subscriptions.shared.SHARED_ANSWER`,
  about 0.6 KB a row), and the hub logs a caller above it instead of cutting (ADR-788 consequences).
  The field
  `shared_truncated` is gone: the answer never cuts `shared`.
  A client ignores it from an older hub; the fixture
  `invalid/shared-truncated.json` refuses it, `valid/shared.json` no longer carries it, and
  `invalid/shared-truncated-not-boolean.json` was removed with the field.
- `GET /v1/me/subscriptions/summary` (`api/subscriptions-summary.response.json`): it counts every such subscription
  as well, so its subscriptions, parts and ranks hold at most 6200 items (200 own records, 1000 token files, 5000 of
  other owners - the bound of `shared`, about 1.1 KB an item, so the answer stays below 8 MiB; before: 1300 with 100
  of other owners, SUB-SUMMARY).

## Amendment of 2026-12-29: the bound says what the hub answers

- `api/device-state.response.json` `subscriptions.shared`: `maxItems` 100000 instead of 10000.
  The hub cuts the list nowhere, because a subscription left out silently would be missing for its sessions, and no reader refuses a longer one.
  So the bound is only the size no installation reaches; an older runner reads the list as before.
