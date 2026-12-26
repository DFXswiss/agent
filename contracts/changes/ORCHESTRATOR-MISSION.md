# ORCHESTRATOR-MISSION – the mission every orchestrator of a user shares

Additive contract changes (ADR-027 section 3): four credential kinds that hold the mission of a user's orchestrators, sealed under the user's credential key, and a filter of the account audit that lists the versions of one record.

## Credential kinds

- `common.json` `credential_kind`: `orchestrator_mission`, `orchestrator_repositories`, `orchestrator_instructions`, `orchestrator_state`.
- New bodies `credentials/orchestrator_mission.json` (`text`, at most 20000 characters), `orchestrator_repositories.json` (`repositories`, at most 200 `owner/name`), `orchestrator_instructions.json` (`instructions`, at most 100 `{text, date}`) and `orchestrator_state.json` (`text`, at most 40000 characters).
- `api/me-credentials-rotate.request.json` and `api/me-credentials-list.response.json`: at most 15 records, one per kind (11 before).

## Refusal

- `common.json`: the reason `orchestrator_only` of `403 forbidden`: an agent that acts as a session of a task reads, writes or deletes one of the four kinds.

## Account audit

- `api/me-audit.request.json`: optional `credential`, the ID of a credential record; it goes without `from` and `to`.

## Older clients

An older agent tool or an older open web page knows eleven kinds.
Once a user stored a document of the mission it cannot read that user's list of records, and it cannot rotate the credential key: it refuses instead of leaving a record out, until it is updated or loaded again.
A runner never gets the kinds.
