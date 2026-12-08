# SUB-SHARED-ALL – contract changes

ADR-027 section 3. ADR-788 section 2 l (the owner's decision of 2026-12-08): the list of the subscriptions of other
owners the caller's sessions may use is never cut - what a session may be placed on is shown.

## API
- `GET /v1/me/subscriptions` (`api/subscriptions-list.response.json`): `shared` lists every such subscription (no
  longer at most 100; the schema's bound is that of `subscriptions.shared` of the device state, 10 000). The field
  `shared_truncated` is gone: the answer never cuts `shared`. A client ignores it from an older hub; the fixture
  `invalid/shared-truncated.json` refuses it, `valid/shared.json` no longer carries it, and
  `invalid/shared-truncated-not-boolean.json` was removed with the field.
