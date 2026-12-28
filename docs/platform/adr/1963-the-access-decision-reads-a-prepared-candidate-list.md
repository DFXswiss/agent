# ADR-1963: The access decision reads a prepared candidate list

Status: Accepted (2026-12-22), option C of #1942.
Amended on 2026-12-27: the lists hold the subscriptions of the second agent program an organization holds as well (sections 1, 2 and 5).
Builds on [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 4, [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 3 and [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md); keeps the record verdict of [ADR-082](082-agent-own-identity.md) section 9.14 and the rule [E-66](../KONZEPT.md#e-66).

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-66](../KONZEPT.md#e-66), [E-73](../KONZEPT.md#e-73)
- Deviates from DESIGN.md: no
- Summary: The hub keeps one derived row per organization and released subscription with what the access decision judged of that subscription that does not depend on the session and does not change by itself - the release and the record's verdict -, rebuilt by the notification worker right after the answer of every write that moves it and by a job right after the start and every minute.
  The decision reads an organization's rows in one statement together with the readings it reads anyway, checks in the same statement that every row was built from the current data, and judges a row that was not through the current path; it never trusts a stale row.
  The result of a record's signature check is stored in its row under a MAC with a key only the hub process holds, so a restart leaves nothing to check.
  Membership, the admin role and the device's eligibility are read at selection time, never taken from a row.

(Numbered after its pull request, `adr/README.md`.)

## Context

Every session start (`POST /v1/tasks`, the registration of `subagent.request` in `POST /v1/device/operations`) and every decision made again runs the access decision (`agent_hub.models.access.decide`).
For the organization's further subscriptions it reads the release rule (`agent_hub.subscriptions.shared.released_in`), the rows of "My subscriptions" with each record's verdict (`agent_hub.subscriptions.summary.shared_rows`, `agent_hub.subscriptions.verdict.of_records`), the limits, the records whose token needs a login and the newest readings, and judges every candidate in the request.
At 1,000 released subscriptions the two calls took 249-447 ms warm and 439-805 ms right after a restart on develop b426e32 (one-core work VM, measured by #1942).
#1942 (option D) made each step cheaper and checks signatures at the write and by a job after the start; on the same VM the calls still took up to 150 ms warm, 101-191 ms after a restart once its job had run and 208-245 ms before (inventory [V7](../hub-call-inventory/V7.md), [V33](../hub-call-inventory/V33.md)).
Two costs remain per request: the release statement and the Python work per candidate, and, after a restart, the signature check of every record and the verification of the membership logs of every record owner's organizations, which the verdict needs to find the author's key.
ADR-1191 section 4 allows "a result prepared in the background and stored, which the call only reads".

The signature-check result is stored protected by a key only the hub holds; derived rows may be rebuilt, and received data is never deleted or overwritten.
A 100 ms repair is never behind a feature switch (ADR-1191 section 6, CONTRIBUTING.md): this decision has none, and a revert undoes it.

## Decision

### 1. The derived table

`hub.access_candidate` holds one row per organization, mode and released further subscription (`org_id`, `platform`, `credential_id`; migration `20261222133005_access_candidate`), with only IDs, flags, versions and times:

- the mode: built for a decision with the verified platform state (a platform device's, or the outage check of an organization) or without it - the release rule and the verdict depend on it, so each mode has rows of its own;
- the release: the owner, whether the use names the organization (`named`) and whether the operator's pool reaches it (`pooled`);
- the record's verdict (`verified` or `unverifiable`) with the author's signing key and its MAC (section 3) and the key ID;
- the versions it was built from (section 2) and the time it was built.

A subscription of the second agent program the organization holds has a row like every other one: its ownership is its release, so `named` is true and the version of the release is the record's own `updated_at`.
Its kind and whether it is the primary record are read live with the row (`candidate_rows.Program`), and it is never among the releases the first program's walk ranks.

No name, no reading, no text of a record and no secret is stored.
`hub.access_candidate_list` holds one row per organization and mode with the versions of the organization's release set and the number of its rows, under a MAC of the hub's key (section 2), so a release that is missing from the table, or a row removed behind the hub's back, is seen as well.

What changes by itself or with every reading is not stored: the newest reading of every record is read live in the same statement, the need marks by the decision's one rule (`NEEDS_LOGIN` of `agent_hub.models.access`) and the limits the hub keeps by their one existing read (`agent_hub.models.limits.states`).
They are index reads of the rows the statement joins anyway, so a row is never stale by a reading, a need or a limit, and needs no end of validity and no rebuild when a window resets (amended at the implementation: the first draft stored them with a `valid_until`; measured, reading them live costs less than checking their versions).

### 1a. An admin's private organization

An admin's private organization P that is served for the organizations its owner is an admin of ([ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md)) needs no list of its own for that set: its decision reads the prepared list of P and the one of each of those organizations and takes their union (`candidate_rows.admin_read`).
The rule over several organizations gives each release the organizations of them its use names and the ones the operator's pool reaches through it (`released_in`), so the release set over all of them is exactly the union of their lists, each release once with the organizations of every list that holds it.
A row's verdict is bound to its record, owner and mode, not to an organization (section 3), so the same record holds the same verdict in every list.
The organizations it is served for are read at selection time, as before (`shared.admin_orgs` with the device, the volume bound counted there); a changed membership or admin role therefore needs no rebuild of any list, and each list stays keyed by one organization and built by the writes and the job of section 2.
The volume bound of ADR-1907 section 7a is held on the set served: the lists are read first, then the candidates over P and those organizations are counted in one statement (`shared.admin_within_bound`), so a release committed after the reading of the rule that pushes the count over the bound is either in the lists read and counted, or not served.
Above the bound, or when the union alone holds more releases than the bound, only P's own list is served (fail closed, logged `admin_private_closed`), as the read with `private` did.
Without the hub's key the candidates are judged in the request over P and those organizations (`candidate_rows.current` with `admin`).
Without such organizations P reads its own list like every other organization.
The union is ordered by record ID, newest first; the decision orders its candidates by key, so this order decides nothing.

### 1b. The organization's records of the second agent program

The list of an organization holds a row for each of these records as well (section 1), and the outage check of the organization reads them there (section 5).
Such a record has no use (`hub.subscription_use`), may be the organization's primary record, and is released to every session of its organization ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md)).
The decision of a session of the second program does not read these rows: it names the records itself, by the session's device and the organizations served, and the union of several lists (section 1a) holds none of them.
The verdict is the same: the decision asks `agent_hub.subscriptions.verdict.of_records` for all of these records at once (`agent_hub.models.access._program_reads`), the rule that also shows them in "My subscriptions".
A record that does not verify is `not_eligible` in the walk, for both programs.

- The signature check itself is not made in the request: the process keeps it from the write, from the pass before the hub serves its first request and from the hourly pass (`verdict.keep`, `verdict.warm`), for the records of both programs, by a digest of the stored bytes and the key.
  A record without a kept check is checked in the request, as a list row that does not hold is (section 2).
- The request reads the digests of the records, the rows of their organizations and their epochs, one statement each, however many records there are.
  An organization holds at most 201 of these records, and those of all organizations an admin's private organization is served for fall under the volume bound of [ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md) section 7a.
- The verdict takes no record out of service that a device would open.
  Every write of such a record stores the signature the hub checked in that write, over the whole header and the ciphertext, and no write changes one of them without the others (`records.verified_record`).
  A device opens a record only by the same rule for its author, its signature and its epoch (`agent_runner.credentials.cache.verify_record`), at every opening.
  A record whose writer has left the organization is therefore refused by both, for both programs; a new login on a device or a new version by an admin makes it serve again.
- A verdict that cannot be given yet refuses no record.
  While a membership log the start of the hub left out is still to be verified (`agent_hub.orgs.logs.LaterLogs`), a request that needs it answers `503 unavailable` with `Retry-After: 1` and changes nothing: the record does not become `not_eligible`, and every session keeps its order.
  The jobs and the notification worker verify the log themselves.
- Reading their rows in the decision as well is not chosen: the union of several lists would have to carry them, for a set that small.

### 2. Versions, and never a stale row

Each row carries the versions of the data it was built from: the record's `version` and `updated_at`, the owner, the use's `set_at` and the key ID of its MAC; the basis of its verdict is bound by the MAC (section 3).
Each list row carries the organization's log head, the platform log's head (only in the mode with the verified platform state: without it neither the rule nor a verdict depends on that log) and the number and newest `set_at` of the uses that name the organization or the pool, together with the number and newest `updated_at` of the second program's subscriptions the organization holds.
It also carries the number of rows the list was written with and a MAC over the organization, the mode, the versions and that number (`candidate_rows.list_mac_of`).
The decision reads the organization's rows of its mode with the current versions in one statement (`agent_hub.models.candidate_rows.READ`), newest change first as the rule orders its releases.
A row whose versions differ from the current ones or whose MAC does not verify, and every release the list does not hold while the list's versions differ, is judged through the current path in the request.
A list whose MAC does not verify, or which holds fewer rows than it was written with, counts as moved.
That is the release rule `released_in` once for the organization and the verdict of each such record (`agent_hub.subscriptions.verdict.judged`); its row is written again in the request's transaction, and the row of a release that no longer exists is removed.
The list row is written again only when every release of the set has a row that holds afterwards; when a row could not be written (its owner's basis moved while it was judged, a platform state no longer at the log's head, a record the hub does not hold as the owner's), the list row is removed, so the next read judges the set again and a release never drops out of the list (review of #1963).
Every write that moves rows builds them right after its answer (option (b)): a write of a further subscription record or of its use, an entry appended to an organization's membership log, an entry appended to the platform log, a new epoch of an owner's `CK` and a rotation of an owner's records.
Each commits at its former cost and then announces the lists it moved with the internal signal `access.candidate_rows` (`candidate_rows.moved`: `record`, `org`, `platform` or `owner`).
It is sent only after the commit, by the routes that commit those writes (`PUT` and `DELETE /v1/subscriptions/{id}`, `PUT /v1/device/subscriptions/{id}`, `agent_hub.orgs.routes._publish_log` for every append of a membership log, `POST /v1/platform/log`, `POST /v1/me/credentials/rotate`, `POST /v1/orgs/{org}/credentials/rotate`); a write that rolls back announces nothing.
The notification worker builds those lists in a transaction of its own (`candidate_rows.after_answer`: `rebuild_record`, `rebuild_org_log`, `rebuild_platform`, `rebuild_owners`); a failure is logged by its kind and left to the job.
Rebuilding them in the writing transaction instead was measured at 1,000 candidates: a log entry, an epoch or a rotation took 80 to 400 ms instead of 1 to 55 ms, and `PUT` and `DELETE /v1/subscriptions/{id}` 52 to 95 ms instead of 5 to 13 ms (hub call inventory, V25), so it was not chosen.
The window from the commit until the worker is done, and a decision inside it, which judges the moved candidates in the request, are measured and recorded in the hub call inventory (V7) as part of its known violation.

The job `access.candidate_rows` reads every list and both modes of every organization a use names or that holds a subscription of the second program, outside any request, at the hub's start and then every minute, which builds every row whose versions or MAC do not hold; a failure of one organization is logged and leaves the others to it.
What no write can build is left to it: every row after a rotation of the hub's key, and the first list of an organization and mode.
Its first pass runs at start, before the hub serves its first request (`at_start`), so no request after a deploy, a restore or a restart judges a list the job could have built.
The first plan made it a pass right after the start that never held the start up.
Then the first `POST /v1/tasks` of an admin's private organization built the three lists of its 180 candidates in the request (180 signature checks and three lists written): 97 to 123 ms by the hub's measure, against 54 to 91 ms for the requests after it (tr-a09b0f6ef0fb, 2026-12-24).
So the pass moved before the first request: work only the first request would pay belongs before the hub serves (ADR-1191 section 4).
Only a pass that cannot read which lists exist stops the start, as every `at_start` job does.
The pass finds the lists, the organizations the uses name and those that hold a subscription of the second program page by page along their keys, at most 500 rows per statement (`candidate_rows.known`), so no statement of it grows with the number of lists or uses.
One statement over all of them took 110.1 ms at 1,000 uses (tr-338c969c3cfa, 2026-12-24), and ADR-1191 holds every statement within 100 ms, a job's as well.

### 3. The stored signature verdict

The verdict of a record is `verified` only when the checks of ADR-082 section 9.14 pass: the header, the author as a writer of the owner's records, the signature under the author's key and the epoch of the owner's `CK`.
Its row stores the verdict with a MAC over the key ID, the mode, the record's ID and owner, the verdict, the SHA-256 of the record's exact stored bytes (header, ciphertext and signature, each prefixed with its length), the author's signing key and the verdict's basis, each prefixed with its length (`candidate_rows.mac_of`).
The basis is the SHA-256 of the owner's registered identity key, the sorted heads `org:seq:hash` of the organizations the owner is an active member of, the head of the owner's own log when an organization owns the record (ADR-1892), the sorted epochs of the owner's `CK` and, in the mode with the verified platform state, the platform log's head (`candidate_rows.BASIS`).
The author's key is derived from exactly these, every log is fixed by its hash chain up to its head, and the epochs decide the last check.
The statement computes the digest of the stored bytes and the basis from the rows it reads, and the decision verifies the MAC; only a row whose MAC verifies over the current digest and basis gives its verdict without a signature check and without a log verification.
A row whose MAC does not verify is ignored, and the record is checked again through the current path.
So a database writer without the hub's key cannot mark a forged record as checked, and a changed record, author key, epoch set, membership log or platform log invalidates the stored verdict.
A verdict is written only when the owner's basis read again after it was made is the one it was made under, and a verdict of the platform mode only while its platform state is the one at the platform log's head: a log entry appended meanwhile leaves the row to the next read.

The digest is kept in the record's row: `hub.credential.record_digest`, computed by the database from the new row's bytes on every insert and every update of its bytes or of the digest itself (trigger `credential_digest`, migration `20261222135549_credential_digest`).
The trigger ignores whatever a writer sends for the column, so only the table's owner, who can disable triggers, could store another value.
Hashing the bytes in the request instead took about 2.3 ms for 1,000 records of 2 KB of ciphertext on a one-core work VM, but grows with the records' size and does not fit at the largest ciphertext a record may have (`MAX_CT_CHARS`, about 64 KB); the stored digest costs the same at any size (amended at the implementation, as the coordinating session ordered on 2026-12-22).
A stored generated column cannot hold it: `convert_to`, which gives the header's bytes, is not immutable in PostgreSQL.
The column only adds what the hub derives from the stored bytes; the existing rows get it by an update of the column alone, which the history triggers leave out like the ciphertext, so nothing received is deleted or overwritten and no history row is kept for it.

### 4. The key

The MAC is HMAC-SHA256 under a key derived from the hub's signing seed `AGENT_HUB_SIGNING_KEY` with HKDF-SHA256 and the label `agent.dfx.swiss/v1/access-verdict-mac` (`agent_hub.crypto.encoding.P` followed by `access-verdict-mac`).
That seed is a secret only the hub process holds: a hub environment secret, a root-owned 0600 file of the hub stack passed as environment, never in the database, an export, a backup or the repository ([04-crypto.md](../spec/04-crypto.md) "Hub response key", [CUTOVER.md](../CUTOVER.md), [ADR-758](758-three-environments-each-follows-its-branch.md) for one key per environment).
No new secret is added: the derived key is computed once per process and lives in its memory only; the label separates it from every signature the seed makes.
It is provisioned with the seed, by the operator, and rotated with the seed and `AGENT_HUB_HUB_KEY_ID`; each row stores the key ID its MAC was made under.
After a rotation no stored MAC verifies: the job rebuilds every row right after the start, and until it has, a decision that meets such a row checks the record in the request, as before this decision.
A rotation is a planned act of the operator; the requests of that window are measured and named in the hub call inventory like every other request.

### 5. What stays in the request

The decision reads at selection time, never from a row: the session's device's eligibility for the owners (`agent_hub.credentials.eligibility.eligible_owners`), the placements on each candidate, the limits that hold for it and for the session only (a refused model, a refusal of the device's runner) and the probation of a record.
Until 2026-12-27 it also read the token files of the device, which are no access any more ([ADR-538](538-a-runner-is-only-hardware.md) section 5a).
The membership and the admin role a release depends on enter the list's versions through the organization's log head, and the release rule is judged again when it moved.
The selection figure, the release of a used-up subscription and the deferral are computed from the live reading and limit with the request's time (`product`, `quotas.subscription_state`).
The row of "My subscriptions" of a candidate (`summary.shared_row`) is made only for the log of a candidate that ends up excluded, as the log shows its figure.
The decision log keeps every candidate as before (`hub.access_decision`), and the outage check of an organization (`access.org_outage`) reads the same list, over the subscriptions of both agent programs.

### 6. Rule E-66

The table holds derived rows only: computed from records, uses, readings, needs, limits and logs, holding nothing the hub received.
A rebuild overwrites a row and removes the row of a release that no longer exists.
No record, release, reading, need, limit, log entry, decision or usage row is deleted or overwritten by this decision.
The backup excludes both tables with that reason (`agent_hub.backup.tables.EXCLUDED`): a restored hub rebuilds them by its job.
Their storage bound is of the kind `entity`: one row per organization and released subscription, and one per organization.

## Consequences

- The decision reads one statement for the organization's further subscriptions and the limits' one read, instead of the release rule, the verdicts and four reads, and it checks no signature and verifies no log for a row that matches, warm or right after a restart.
- A write of a subscription record writes its rows in the same transaction; a write that releases a subscription to many organizations writes one row per organization and mode with a list.
- A write of a subscription record takes the rebuild of the lists it moves in its own transaction; a log entry, an epoch and a rotation leave it to the notification worker right after their answer, with the job as the backstop (section 2).
- The first decision of an organization and mode without a list and a decision inside the window after a write, before the notification worker rebuilt the moved lists, judge the candidates in the request, as before this decision; at 1,000 candidates such a request took 89 to 280 ms, a recorded known violation (V7).
- Since the job's first pass runs before the hub serves (`at_start`), a start, also one after a rotation of the hub's key, opens no such window; the pass delays the start by its time (170 to 215 ms at 1,000 candidates).
- A database writer without the hub's environment can still remove or change rows; the decision then judges those candidates through the current path, so the worst effect is time, never a forged verdict.
- The figures before and after, the method and the restart the timing test uses are in the hub call inventory (V7, V33) and the pull request.

## Alternatives considered

- Storing nothing and waiting for the signature warm-up before serving (#1942 option A): no new trust in the database, but the warm case stays over the bound at 1,000 candidates; not chosen.
- A new secret of its own for the MAC: a second key to provision, keep and rotate, with no protection the derived key lacks; the seed is already the hub's own secret held the same way.
- Marking rows stale instead of removing them: the table would grow with every withdrawn release and every read would skip stale rows; derived rows may be rebuilt instead.
