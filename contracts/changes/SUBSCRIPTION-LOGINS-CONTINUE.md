# SUBSCRIPTION-LOGINS-CONTINUE – every login continues the tasks it serves, and the platform makes one for every record

The decisions are [ADR-371](../../docs/platform/adr/371-stuck-tasks-the-platform-repairs-itself.md) and [ADR-1882](../../docs/platform/adr/1882-review-2-prefers-the-accepted-second-program-model.md), "The platform logs every primary record in again".
ADR-027 section 2: no schema changes; the same requests do more, on top of [PR-4098](PR-4098.md), for both subscription kinds.

## Changed

- `PUT /v1/subscriptions/{id}` and `PUT /v1/device/subscriptions/{id}` with a login of a person's record mark the owner's tasks that failed for want of access, as the write by kind does.
- `PUT /v1/device/credentials/{owner}/{kind}` with `renewal` and an `address`, a login the platform made itself, continues the owner's waiting tasks like a login by request.
- `PUT /v1/subscriptions/{id}` with `same_login` continues no task: only the name, note, mailbox or use changed.
- A runner sends that same write for the primary record of the first program too, after its own login, as for the second program's.
  Its `quota.need` of such a record names the blockers of every other record (`mailbox_missing`, `human_check`, `login_failed`) instead of always `manual`.

## Compatibility

- A runner sends its own login of the first program's primary record only to a hub that announces `subscriptions.primary_renewal`; towards an older one the need stays `manual`.
- An older runner reports `manual` as before, and the hub takes both.
- Requests and answers keep their fields.
