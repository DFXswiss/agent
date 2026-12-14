# KAS-01 – contract changes

ADR-027 section 3 (additive).
Owning document: 11-agent-access.md section 8.4 (`subscriptions mailbox --from-kas`).

## Common (`common.json`)
- `credential_kind` adds `kas`.

## Credentials (`credentials/`)
- New body `kas {login, password}`: the login of the user's KAS account at the mail provider (`^[a-z0-9]{1,32}$`)
  and its password (1 to 1024 characters).
  Sealed under the user's `CK` like every credential body; one record per
  user, written and used only by the user's agent tool (`credentials set-kas`, `subscriptions mailbox --from-kas`).

## Audit (`audit/credential.put.json`, `audit/credential.delete.json`)
- The detail `kind` takes `kas` (through `credential_kind`).
