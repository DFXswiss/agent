# REG-01 – contract changes

ADR-027 section 3 (additive). A registration through an invitation that fails because the new passkey gives no PRF
output (KOR-22) was audited only as `invite.release`, the same action as the 24 h orphan job; operations had to read
logs to tell the two apart and to count the failures.

## `enums/audit-actions.json`, `audit/auth.registration_failed.json` (additive)

New action `auth.registration_failed` (group `auth`), written by `DELETE /v1/me/registration` next to
`invite.release` (actor `user`, target the invitation). Detail `{invite_id, kind, reason}`; `reason` is what the hub
sees itself before it deletes the rows: `prf_missing` when no passkey of the user ever stored its slot with a PRF
output (`passkey.prf_seen`), else `withdrawn`. The request and answer of the endpoint are unchanged; the hub does not
take the reason from the browser.
