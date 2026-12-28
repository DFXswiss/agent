# The organization's subscription of the second agent program

ADR-1882 as amended on 2026-12-21 (owner decision: the subscription of the second program is held by the organization like its first-program subscriptions, ADR-1892).
An organization holds one primary `openai_subscription` record under its credential key; every session of the organization pinned to the second program's family runs on it before its owner's own record.

Under [KONZEPT E-95](../../docs/platform/KONZEPT.md#e-95) (ADR-1892 section 6 as amended on 2026-12-21) only central executors read the organization's key: the login, the renewal, the re-reading and the opening of the record are a central executor's, and a session gets it only in the relay form.

- `requests/program.login.request.json`: optional `owner`, the organization whose subscription an admin logs in (as `owner` of `claude.login`); the hub sends it only to a central executor that holds the organization's credential key, which stores the result as the organization's record under that key.
- `api/org-subscriptions.response.json`: optional `program_records`, the organization's primary records of the second program's subscription kind (at most one, `{kind, record}`), which every admin's client lists and seals again with every rotation of the organization's key.
- `api/org-credentials-rotate.request.json`: `records` admits one record more (`maxItems` 220 to 221), the organization's primary record of each kind of the second program's subscription, which every rotation carries with its subscriptions and `github` records; an older client sends no more than before.
- No new form of the access order: the organization's record is ordered as a subscription of the organization (`access_order` with `source` `shared` and its `subscription_id`), which `common.json` already admits.
- `PUT /v1/device/credentials/{owner}/{kind}` and `GET /v1/device/credentials/{owner}/{kind}` take the organization as `owner` for that kind only, for a central executor that holds the organization's credential key; their bodies are unchanged.

Roll-out: update the hub first, then the runners, then the agent tool.

- An older hub answers no `program_records`; the tool reads the field only when it is there.
- An older agent tool's `subscriptions org-rotate` does not read `program_records`: once the organization holds the record, the hub refuses its rotation with `409 version_conflict` (all or nothing), and the admin rotates with an updated tool.
- `GET /v1/orgs/{org}/models` counts the organization's record of the subscription kind for the models of the second program (one indexed probe); its answer's form is unchanged.
- An older hub refuses `program.login` with an `org_id` (`403 forbidden`): the admin's login waits for the update of the hub.
- The hub orders the organization's record only to a session in the relay form; an older central executor's relay answers that order `order_invalid` and the session takes the hub's next order; the owner's own record still serves it there (the hub counts a refusal by an executor that serves the relay for the organization's record, `access.org_program_step`).
  A runner device's direct path refuses such an order (`order_invalid`) in every version.
- An older central executor ends a `program.login` whose body names `owner` with `upstream_error` before anything starts: the admin's login waits for the executor's update.
- The runner version rises by one raise file (`agent_runner.sync.ws.RUNNER_VERSION`, recorded as `runner_raises/PR-1979.json` of both packages with the kind `rule`, ADR-1299 amendment of 2026-12-22): a central executor of the version before refuses both forms above.
  The hub's `MINIMUM` stays 6 (ADR-1932: the minimum rises for VM operation only), so an older runner keeps its work and the two refusals above hold for it.
- A central executor of the runner version before this raise that holds the organization's key gets the change notice of the organization's record, but never reads the record, and repeats its refresh until it is updated; this ends with the roll-out.

## Amendment of 2026-12-23: the rule of the first-program subscriptions

ADR-1882 as amended on 2026-12-23 (owner decision: the stored subscription of the second program is held exactly like the organization's first-program subscriptions).
No body, field or form of any contract changes; who may call changes:

- `program.login` naming the organization goes to every device that holds the organization's credential key, as `claude.login`; `GET /v1/me/devices?purpose=program_login&org=` lists every such device.
- `GET` and `PUT /v1/device/credentials/{org}/openai_subscription` take every device that holds the organization's key; the renewal without a request stays the elected device's.
  Since [PR-3394](PR-3394.md) `agent_hub.credentials.renewal.may_renew` decides which device writes that renewal: also the device that wrote the stored version.
- The change notice and the hint `credentials {org}` of the record go to every holder of the organization's key.
- The hub orders the record (`access_order` `shared` with its `subscription_id`) to a session whose device holds the organization's key, as the organization's first-program subscriptions, without a relay.
- `POST /v1/orgs/{org}/subscription-transfers` and its items also move a person's one primary `openai_subscription` record to the organization's one record of the kind and back; a job towards an owner that holds one already is `409 conflict` with the reason `exists`.
  A second job of a login whose item is pending is `409 conflict` with the reason `duplicate` and that job's `transfer_id` (a new optional field of the error `detail` in `common.json`), and an item written over a renewal is `409 version_conflict`.
  A start releases a pending item of the login that can no longer finish (an hour old, its starter no admin, or a job towards another organization): it ends `failed` with the reason `released`, a client's reason as before.
- `common.json`: the error `detail` reason `transfer_item_moved`, which the hub answered for an item whose record changed owner since `#1892` without the contract naming it, is now listed.
- `GET /v1/me/subscriptions/summary` names the organization's record to every member as a row of source `shared` with the provider `openai`, no longer the person's own row of source `program`.

Roll-out: update the hub and the runners together, then the agent tool.

- An older runner (below the raise `runner_raises/PR-2227.json`) refuses the order `shared` of the family on its direct path (`order_invalid`); the hub then orders the owner's own record of the family, else a wait.
- An older runner refuses an admin's `program.login` for the organization unless it is a central executor, and re-reads the organization's record only as one; the hub's `MINIMUM` stays as it is.
- The hub now notices every holder of the organization's key of a change of the record (`credentials.notices.note_change`, `records.put_record`, the rotation).
  A holder below the raise that is no central executor never reads the record (its `identities.refresh` reads it only as a central executor).
  So it keeps the notice, lists the organization in `credentials_changed` and refreshes it at every reconcile until it is updated; this ends with the roll-out of the runners and changes nothing it serves.
- An older agent tool has no `subscriptions transfer --program`; nothing else of it changes.
- A runner below the raise `runner_raises/PR-2266.json` keeps the token of the organization's record under an order of the owner's own record of the same version, and withdraws on a purge by the session's owner outside the session's lock, so the move withdraws the sessions already on the organization's record: the move waits until every runner of the organization's devices carries that raise.
- An older tool reads no `transfer_id` of the `duplicate` refusal and answers it as a hub refusal; the job is still resumed with `--job`.
- A runner below the raise `runner_raises/PR-2311.json` keeps another record of the same owner at the same version in its gateway (its stamp names no record), and refuses a record of another ID at a lower version than the cached one (`version_conflict`).
- Such a runner also keeps the former owner's, record's or pool entry's token when the guest refuses the credential of a change of holder, so the organization's login is moved only once every runner of the organization's devices carries that raise as well.
- A runner below the raise `runner_raises/PR-2334.json` writes no holder ahead of a delivery that changes a held one, empties the holder on `credential_missing`, treats every guest refusal as not taken, decides the order, the renewal and a purge after its restart without the kept holder, and delivers a resume without checking that the opened record is still cached.
- A runner with that raise counts only `404 not_found` and `400 request_invalid` of the guest's credential route as not taken (no new body or code).
- A runner below the raise `runner_raises/PR-2349.json` installs a start's or resume's stamp before its guest confirms it, lets a binding made before a delivery renew or shield a session, keeps no access kind with the holder, sends a withdrawal waiting behind a moved resume to the former VM, and only defers a reprovisioning of an unknown holder.
  The organization's login is moved only once every runner of the organization's devices carries that raise; no body, code or field of a contract changes.
- A runner below the raise `runner_raises/PR-2365.json` may deliver a resume onto the owner's own first-program subscription or API key whose record was purged while the guest created the session; no body, code or field of a contract changes.
- A runner below the raise `runner_raises/PR-2371.json` does not open the shared entry a session's row keeps as its holder once the binding changed, tests a waiting subagent's binding instead of its installed entry, and keeps a proposal after a failed attempt.
  It also withdraws a session without an order whose holder is unknown without a verified end of a release, and has no backfill of the holder of a session from before it was kept.
  It also skips the complete list after a restart without a pool, renews a row that holds a shared entry or the API key by its stale stored kind, keeps a session of unknown holder that an interrupted move took off the pool, guesses the kind of a known holder, and forgets a verified end of a release once the new token's expiry is near.
  It also keeps an owner's stamp of the other access kind under an order, puts the own record in place of a held entry or withdraws it when the desired state has no list of shared subscriptions or no pool can be made, and may publish an expired token or let two refreshes discard each other's release decisions.
  It also repeats an order whose access the gateway already holds without making the row follow it, may hand out a token that lapsed during the refresh, and may decide a renewal on the list of one refresh with the entries of another; no body, code or field of a contract changes.
- The hub holds at most one pending transfer item per record (unique index `subscription_transfer_item_one_pending`); its migration releases older duplicates (`failed`, reason `released`), and a start reserves its further records as well, so a second job of such a login is `409 conflict` (`duplicate`) as for the primary one.
- The hub refuses a repeat of a `program.login` write that names another record than the request's first stored write (`400 request_invalid`, pointer `/record/header/id`, an existing form).
- Every runner, older or new, reports that refusal as `upstream_error`, so no runner raise is needed and no second record of the login is created under the former owner.
- The item's write of a transfer is `409 conflict` with the reason `in_use` (an existing form) while the login's former owner has an active `program.login`, bound or not (hub migration `20261223233051_transfer_login_open_any`), because the previous hub code may still serve its write without checking the binding; the tool reports it, and `--job` repeats the move once that request ended.
- The hub's login write takes no lock on its request's row: the binding is a row of its own (hub migration `20261224005232_request_binding`), so the write never waits for a request's response, delivery, expiry or replacement, and its answers keep their forms.
- After a rollback the previous hub code's repeat of a login write that names another record than the request's binding fails and stores nothing (hub migration `20261224012514_request_binding_kept`), also after the person deleted the record, so the request keeps its first record ID; no deletion changes.
- That code answers such a repeat `500`, which the runner does not repeat (it repeats only `hub_unreachable`, after 1, 2 and 4 s), so the login ends as failed and the person logs in again.
- A repeat of the same sealed write (the same record ID) after a deletion can store that record again under the previous hub code, as before this change.
- A runner below the raise `runner_raises/PR-2375.json` drops a purge whose task failed before it decided the session, so a deleted login can stay live; no body, code or field of a contract changes.
- An older tool reports its own error for a late failure of an item that had already failed, while the job's items name the stored reason; the answer of `PUT {failed}` is unchanged.
