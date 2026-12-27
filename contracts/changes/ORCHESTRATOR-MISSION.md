# ORCHESTRATOR-MISSION – the mission every orchestrator of a user shares

Additive contract changes (ADR-027 section 3): four credential kinds that hold the mission of a user's orchestrators, sealed under the user's credential key, and a filter of the account audit that lists the versions of one record.

## Credential kinds

- `common.json` `credential_kind`: `orchestrator_mission`, `orchestrator_repositories`, `orchestrator_instructions`, `orchestrator_state`.
- New bodies `credentials/orchestrator_mission.json` (`text`, at most 20000 characters), `orchestrator_repositories.json` (`repositories`, at most 200 `owner/name`), `orchestrator_instructions.json` (`instructions`, at most 100 `{text, date}`) and `orchestrator_state.json` (`text`, at most 40000 characters).
- `api/me-credentials-rotate.request.json` and `api/me-credentials-list.response.json`: at most 15 records, one per kind (11 before).

## Refusal

- `common.json`: the reason `orchestrator_only` of `403 forbidden`: an agent that acts as a session of a task reads, writes or deletes one of the four kinds.

## The base of a write

No field changes: `expected_version` and the signed `header.id` of `PUT /v1/me/credentials/{kind}` name the version and the record a write is based on.
Another version is `409 version_conflict`, another record `400 request_invalid` with the pointer `/record/header/id`, also when both records are at the same version because the document was deleted and created again.
A document of the mission is never created under the ID of a deleted record of the user: `409 id_conflict`, an existing code of the route.
The agent tool takes both from the caller (`mission set --base-version --base-record`).

## Account audit

- `api/me-audit.request.json`: optional `credential`, the ID of a credential record; it goes without `from` and `to`.

## Older clients

An older agent tool or an older open web page knows eleven kinds.
Once a user stored a document of the mission it cannot read that user's list of records, and it cannot rotate the credential key: it refuses instead of leaving a record out, until it is updated or loaded again.
A runner never gets the kinds.
