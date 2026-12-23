# REVIEW2-REFUSAL – a refused reviewer names its reason, an organization's login without relay fails at once

DFXswiss/intern#787 item 2.
All changes are additive (ADR-027 section 3); the closed list of operation error codes is unchanged.

## Device: `POST /v1/device/operations`
- New field `review2_refused` `{reason}` of a refusal (`api/device-operations.response.json`): a `subagent.request` for the reviewer of a base's preferred Review 2 model (ADR-1882 decision 4) that the hub rejects `combination_unavailable` names `logs_read`, `credential_missing` or `no_device`, also on a repetition.
- The field has a branch of its own: a rejection with `combination_unavailable` (the only state the hub answers that code with) may carry it, and only as an object (never null); the branch of every other refusal excludes that code and never carries the field, and its absence stays valid for an older hub.
- The runner version rises by one (`runner_raises/PR-2220.json`, kind `rule`); `MINIMUM` is unchanged.
- Answered only to a device whose runner announced the feature `refusal.review2`: the parser of an older runner refuses an unknown field of the answer and keeps reading the code's sentence.
- A reviewer that no device but its parent's takes (none announces the program's runtime and `capacity.move` with room) is now `rejected` `combination_unavailable` with `no_device` instead of `denied` `model_not_allowed`.

## Attention
- New reasons `review2_logs_read`, `review2_credential_missing` and `review2_no_device` of the category `blocked` (`contracts/enums/attention.json`), derived by rule 3b from the refused operation of the main session's last turn.
- A client that does not know them shows the generic text of the category, as for every added reason.

## Device requests
- New failure code `relay_missing` (`requests/objects.json` `failure_code`): a central executor without its model relay answers an admin's `program.login` for the organization with it at once instead of ignoring the request (ADR-538 section 3a).

## Data
- New column `hub.operation.refusal_reason` (migration `20261223105840_operation_refusal_reason`, nullable, no backfill).
- New partial index `hub.session_origin_operation` (migration `20261223114939_session_origin_operation`, built concurrently): the child of a repeated registration, which read every session before.
