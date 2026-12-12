# INVITE-STATUS – contract changes

ADR-027 section 3. The hub computes what the web client and the agent tool computed each on their own (owner's
decision of 2026-12-04: a business state is computed once, by the hub).

## `api/org-invites-list.response.json`: `status`, `accepted_by`

Each listed invitation carries `status`, where it stands for its inviter (KOR-36, ADR-073): `revoked` > `expired` (an
accepted one too, once its expiry passed) > `accepted` > `settled` (the account that registered with it is an active
member now) > `registered` > `opened` > `open`; and `accepted_by`, the member who joined with it (the principal its
`accept` admitted for `accepted`, the registered account for `settled`, else null).
Both are required: the web client
is served by the same hub and reads them; the agent tool leaves a row without a known status out (an older hub).
The
browser and the tool keep one check of their own, against their verified log: they show a row only when the log knows
it with the row's kind, `accepted` only with the log's `accept` (and the principal it admitted, where the log names it),
an open status only while the log has neither revoked nor accepted it, and `settled` only when `accepted_by` is an
active user member of the log; any other row is left out.
New fixture
`fixtures/api/org-invites-list.response/valid/statuses.json` (one row per status; the hub test checks it against
`status_of`, the web test renders it, the tool test prints it); new invalid fixtures `missing-status.json` (the old
form) and `unknown-status.json`.

## `api/platform-invites-create.request.json` / `.response.json`: `hours`, `expires_at` answered

The request names the validity in whole `hours` (1-720); the hub sets `expires_at` = its own clock + `hours` and answers
`{expires_at}` (an identical repeat answers the stored expiry again).
Clients before this change sent an absolute
`expires_at` they computed with a margin for clock skew; the hub still takes that form (agent tools on devices update
later than the hub), exactly one of the two (`400 request_invalid` with the pointer `/hours` otherwise).
The answer was
`{}` before; clients that ignore the answer are unaffected.
New fixtures `valid/hours.json`,
`invalid/{hours-and-expires_at,missing-hours,hours-zero,hours-above-720,wrong-type-hours}.json`; the response's
`valid/basic.json` carries `expires_at`, `invalid/missing-expires_at.json` is the old empty answer.
