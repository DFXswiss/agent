# RUL-01 – contract changes

ADR-027 section 3 (additive).
Decision: ADR-344 (personal harness rules, rule E-48).

## Common (`common.json`)
- `credential_kind` adds `personal_rules`.

## Credentials (`credentials/`)
- New body `personal_rules {text}`: Markdown, 1 to 20 000 characters, at least one character that is not a space, tab
  or line break, no NUL.
  Sealed under the user's `CK` like every credential body.

## Guest (`guest/sessions-create.request.json`)
- `POST /v1/sessions` adds the optional `harness.personal_rules` (1 to 20 000 characters): the task owner's rules,
  rendered by the guest as the last block of the harness file.
  Sent only to guests 0.17.0 and later; an older guest
  gets them quoted at the end of `harness.context_markdown`.

## Audit (`audit/credential.put.json`, `audit/credential.delete.json`)
- The detail `kind` takes `personal_rules` (through `credential_kind`).
