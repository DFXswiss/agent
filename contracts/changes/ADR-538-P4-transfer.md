# ADR-538 step P4 – contract changes (the guest's part of a handed-over operation)

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: ADR-538 section 4b ("The operation protocol (P4)") points 1 to 5, rule E-62; formats 04-crypto.md §4.15f and §4.15g.
This change is the guest change `ADR-538-P4-transfer` that section 4b point 1 names: the guest takes the key of the central executor the hub named for an operation, seals the operation's `params` item and its export to it, and opens what the executor sealed to the boot key.
Nothing calls these routes yet: the runner's part (05-runner.md §12.5) comes with a later pull request of step P4.

## Guest control routes (03-api.md section 7.1)

Producer of the requests: the runner; consumer: the guest's control process.

- `PUT /v1/sessions/{id}/handover/{operation_id}`: `guest/session-handover.request.json` `{executor, seq, kem, type}` → `guest/session-handover.response.json` `{}`.
- `POST .../export`: `guest/session-handover-export.request.json` `{kind, dir, paths?, object_format?}` → `application/octet-stream` of framed sealed parts; `guest/session-handover-export.response.json` describes its headers `X-Export-Files` and `X-Export-Bytes` (`response_kind` `parts`).
- `POST .../params`: `guest/session-handover-params.request.json` `{params}` → `guest/session-handover-params.response.json` `{item}`.
- `POST .../result`: `guest/session-handover-result.request.json` `{sealed}` → `guest/session-handover-result.response.json` `{state, type?, result?, boot_key?}`.
- `POST .../transfer`: query `guest/session-handover-transfer.request.json` `{dir, replace, changes?}`, header `X-Transfer-Key`, body of framed sealed parts (`request_kind` `query+parts`) → `guest/session-handover-transfer.response.json` `{state, files?, bytes?, type?, result?, boot_key?}`.
- `contracts/guest/INDEX.json` lists the five routes; fixtures `fixtures/guest/session-handover*/{valid,invalid}/basic.json`.
- Guest change file `src/agent_guest/contract_changes/ADR-538-P4-transfer.json` (ADR-491): the guest version moves, and a gate for this guest is `guest_features.Change("ADR-538-P4-transfer")`.
  It is not part of the minimum guest stand (`agent_runner.vm.guest_stand.MIN_CHANGES`): a guest without it keeps the former path (ADR-538 section 4b point 1).

## Rules without a contract change

- A part on the wire of these routes is its length as 4 bytes big-endian followed by its bytes; the descriptor `{bytes, parts, sha256}` of a transfer travels only inside a seal (the result sealed to the boot key, or the envelope inside the `params` item), never in a header or a query.
- The guest's control process holds the executor, the envelope of an export and the transfer a result named in its memory only, per session and operation; they go with the session and with a restart of the process (a result for an earlier boot key is then `stale`).
- The keeper's archives (`keeper_export`, `keeper_import`) were never offered and left with the branch keeper (ADR-1316 P9a, decision D-4: the hub orders the fix, the session commits); the runner's `central.handover` refuses a header that names one (`header_invalid`).

## Compatibility

Either order.
A runner before this change never calls the routes.
A runner with the runner's part of P4 hands an operation over only for a guest that reports this change (ADR-538 section 4b point 1); every other session keeps the pipeline of 05-runner.md §12.
