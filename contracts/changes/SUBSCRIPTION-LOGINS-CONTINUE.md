# SUBSCRIPTION-LOGINS-CONTINUE – every login continues the tasks it serves, and the platform makes one for every record

The decisions are [ADR-371](../../docs/platform/adr/371-stuck-tasks-the-platform-repairs-itself.md) and [ADR-1882](../../docs/platform/adr/1882-review-2-prefers-the-accepted-second-program-model.md), "The platform logs every primary record in again".
ADR-027 section 2: no schema changes; the same requests do more, on top of [PR-4098](PR-4098.md), for both subscription kinds.

## Changed

- `PUT /v1/subscriptions/{id}` and `PUT /v1/device/subscriptions/{id}` with a login of a person's record mark the owner's tasks that failed for want of access, as the write by kind does.
- `PUT /v1/device/credentials/{owner}/{kind}` with `renewal` and an `address`, a login the platform made itself, continues the owner's waiting tasks like a login by request.
- `PUT /v1/subscriptions/{id}` is a login unless it says `same_login`; a new name, note or mailbox continues no task.
- The same request with a `use` that releases the record to the pool, an organization or its person for the first time continues the tasks it then serves, also with `same_login`.
- A runner announces `subscriptions.own_words`: the owner's primary `claude_subscription` record stays the login of the own sessions with a name or a note when its sealed `use` names the owner, and a `claude.login` without `subscription_id` keeps the stored name, note, use and mailbox.
- A runner refuses an order `own` for a record of either kind whose sealed `use` does not name the owner, with the reason `sealed_use`, which `access_refused` already has.
  It refuses a `claude_subscription` with a name or a note and without a `use` in the same way; an `openai_subscription` like that serves the owner as before, because such primary records are in use.
- The clients and the login on the device seal the `use` that names the owner with the first name or note of a primary record of either kind; the request names no `use`, which would end the mark.
- A runner sends that same write for the primary record of the first program too, after its own login, as for the second program's.
  Its `quota.need` of such a record names the blockers of every other record (`mailbox_missing`, `human_check`, `login_failed`) instead of always `manual`.
- `POST /v1/orgs/{org}/subscription-transfers` and its item take the caller's primary `claude_subscription` record as they take the `openai_subscription` one.
  It becomes a further record of the organization; back at the person a record of either kind is the primary one while the person holds none of its kind.
  It stays a further one when the item's `use` names the pool or anybody in `orgs`, when the item names no `use`, and while a device of the person has not announced `subscriptions.own_words`: for a record of either kind when the item does not say `own_words`, for a `claude_subscription` record also when it says `true` ([SUBSCRIPTION-WAY-BACK-SAID](SUBSCRIPTION-WAY-BACK-SAID.md)).
  The marks of a used-up quota and the reading of a primary record go with it both ways.
- The item of a `claude_subscription` record is `409 conflict` with the reason `in_use` while the former owner has an open `claude.login`, as that of an `openai_subscription` record with an open `program.login`.
- The item of a record of either kind is `409 conflict` with the reason `in_use` as well while a device may still write a renewal it claimed for the stored version, in both directions.
- The clients name no `use` for a record that comes back with the use that names nobody, so it stays a further one.
  One with a name or a note that served the organization alone holds the `use` that names the person instead, and its item names the empty one.
  One that stays a further one, beside the person's primary record or because of an older device, holds no `use` then, so its next name releases it to nobody; its item carries no `use` either, so the hub keeps it a further one.
- A device's return of a renewal claim (`returned`) with a `claim_id` counts only for the claim that was made with that ID, also after a set-back to a hub that knows no ID.

## Compatibility

- A runner sends its own login of the first program's primary record only to a hub that announces `subscriptions.primary_renewal`; towards an older one the need stays `manual`.
- An older runner reports `manual` as before, and the hub takes both.
- An older hub answers the move of the primary `claude_subscription` record with `400 request_invalid` at `/subscriptions`; nothing moves, and the clients say so.
- The clients give that primary record its first name or note only while every active device of the owner announced `subscriptions.own_words`, and `claude login` goes only to a device that did: an older runner takes a named record for a further one, and stores a login without the kept fields.
- An older client offers no such move; for it only `in_use` is new, which it knows from the other kind.
- An older client names that empty use, and the record can become the primary one; the runner then refuses it for the own sessions until its owner chooses its use again and logs in.
- An older runner claims no renewal, so its renewal holds no move up.
- Requests and answers keep their fields.
