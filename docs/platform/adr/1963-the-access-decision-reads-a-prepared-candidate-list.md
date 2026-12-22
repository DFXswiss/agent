# ADR-1963: The access decision reads a prepared candidate list

Status: Accepted (2026-12-22), the owner's order of 2026-12-21 (option C of #1942) and the owner's decisions of 2026-12-22.
Builds on [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 4, [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 3 and [ADR-788](788-one-rule-for-the-subscription-list-and-placement.md); keeps the record verdict of [ADR-082](082-agent-own-identity.md) section 9.14 and the rule [E-66](../KONZEPT.md#e-66).

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-66](../KONZEPT.md#e-66), [E-73](../KONZEPT.md#e-73)
- Deviates from DESIGN.md: no
- Summary: The hub keeps one derived row per organization and released subscription with everything the access decision computes for that subscription that does not depend on the session, rebuilt in the transaction of every write that changes it and by a job for rows whose time has passed.
  The decision reads an organization's rows in one statement, checks in the same statement that every row was built from the current data, and judges a row that was not through the current path; it never trusts a stale row.
  The result of a record's signature check is stored in its row under a MAC with a key only the hub process holds, so a restart leaves nothing to check.
  Membership, the admin role and the device's eligibility are read at selection time, never taken from a row.

(Numbered after its pull request, `adr/README.md`.)

## Context

Every session start (`POST /v1/tasks`, the registration of `subagent.request` in `POST /v1/device/operations`) and every decision made again runs the access decision (`agent_hub.models.access.decide`).
For the organization's further subscriptions it reads the release rule (`agent_hub.subscriptions.shared.released_in`), the rows of "My subscriptions" with each record's verdict (`agent_hub.subscriptions.summary.shared_rows`, `agent_hub.subscriptions.verdict.of_records`), the limits, the records whose token needs a login and the newest readings, and judges every candidate in the request.
At 1,000 released subscriptions the two calls took 249-447 ms warm and 439-805 ms right after a restart on develop b426e32 (one-core work VM, measured by #1942).
#1942 (option D, owner, 2026-12-21) made each step cheaper and checks signatures at the write and by a job after the start; on the same VM the calls still took up to 150 ms warm, 101-191 ms after a restart once its job had run and 208-245 ms before (inventory [V7](../hub-call-inventory.md#v7), [V33](../hub-call-inventory.md#v33)).
Two costs remain per request: the release statement and the Python work per candidate, and, after a restart, the signature check of every record and the verification of the membership logs of every record owner's organizations, which the verdict needs to find the author's key.
ADR-1191 section 4 allows "a result prepared in the background and stored, which the call only reads".

The owner decided on 2026-12-22, verbatim: "agent#1963: store the signature-check result protected by a key only the hub holds; derived rows may be rebuilt, received data is never deleted or overwritten."
A 100 ms repair is never behind a feature switch (ADR-1191 section 6, CONTRIBUTING.md): this decision has none, and a revert undoes it.

## Decision

### 1. The derived table

`hub.access_candidate` holds one row per organization and released further subscription (`org_id`, `credential_id`), with only IDs, flags, figures and times:

- the release: the owner, whether the use names the organization (`named`) and whether the operator's pool reaches it (`pooled`);
- the record's verdict (`verified` or `unverifiable`) with its MAC (section 3);
- the need mark: the measuring device reported the token expired or refused since the record's newest version (`NEEDS_LOGIN` of `agent_hub.models.access`);
- the limit the hub keeps for it (`exhausted`, `blocked`, `deferred` or none) and its end;
- the newest reading's windows, each with its used share and its reset as integer milliseconds, whether the reading is readable, and its time;
- `valid_until`: the earliest time at which the row's content changes by time alone (the end of its limit), None without one;
- the versions it was built from (section 2) and the time it was built.

No name, no reading's device, no text of a record and no secret is stored.
`hub.access_candidate_list` holds one row per organization with the versions of the organization's release set (section 2), so a release that is missing from the table is seen as well.
An organization that #1907 adds as a source of releases (an admin's private organization taking the releases of its admin organizations) gets its rows the same way: one more row per organization and release, built by the same rule the decision uses.

### 2. Versions, and never a stale row

Each row carries the versions of the data it was built from: the record's `version` and `updated_at`, the use's `set_at`, the reading's `fetched_at`, the need's `fetched_at` and cause, the newest change of the limits of its key, and the basis of its verdict (section 3).
Each list row carries the organization's log head, the platform log's head and the number and newest `set_at` of the uses that name the organization or the pool.
The decision reads the organization's rows together with the current versions in one statement.
A row whose versions differ from the current ones, whose `valid_until` has passed, whose MAC does not verify, and every release the list does not hold while the list's versions differ, is judged through the current path (`released_in`, `shared_rows`, the verdict of `agent_hub.subscriptions.verdict`) in the request, and its row is written again in the request's transaction.
The rows are rebuilt in the transaction of every write that changes one: a record stored or rotated, a use set, a reading stored, a need reported, a limit written or ended, an entry appended to a membership log or to the platform log, an epoch of an owner's `CK` added.
The job `access.candidate_rows` rebuilds the rows whose `valid_until` has passed and every row whose versions or MAC do not match, outside any request, right after the hub's start and then every minute.
A write path that does not rebuild costs time, never a wrong decision: the version check catches it.

### 3. The stored signature verdict

The verdict of a record is `verified` only when the checks of ADR-082 section 9.14 pass: the header, the author as a writer of the owner's records, the signature under the author's key and the epoch of the owner's `CK`.
Its row stores the verdict with a MAC over the record's ID and owner, the SHA-256 of the record's exact stored bytes (header, ciphertext and signature, each prefixed with its length), the author's signing key, the sorted epochs of the owner's `CK`, the verdict's basis and the key ID.
The basis is the SHA-256 of the owner's registered identity key, the sorted heads `(org, seq, hash)` of the owner's organizations and the platform log's head: the author's key is derived from exactly these, and every log is fixed by its hash chain up to its head.
The decision recomputes the digest of the stored bytes and the basis from the statement's result and verifies the MAC; only a row whose MAC verifies over the current digest, epochs and basis gives its verdict without a signature check and without a log verification.
A row whose MAC does not verify is ignored, and the record is checked again through the current path.
So a database writer without the hub's key cannot mark a forged record as checked, and a changed record, author key, epoch set, membership log or platform log invalidates the stored verdict.

### 4. The key

The MAC is HMAC-SHA256 under a key derived from the hub's signing seed `AGENT_HUB_SIGNING_KEY` with HKDF-SHA256 and the label `agent.dfx.swiss/v1/access-verdict-mac` (`agent_hub.crypto.encoding.P` followed by `access-verdict-mac`).
That seed is a secret only the hub process holds: a hub environment secret, a root-owned 0600 file of the hub stack passed as environment, never in the database, an export, a backup or the repository ([04-crypto.md](../spec/04-crypto.md) "Hub response key", [CUTOVER.md](../CUTOVER.md), [ADR-758](758-three-environments-each-follows-its-branch.md) for one key per environment).
No new secret is added: the derived key is computed once per process and lives in its memory only; the label separates it from every signature the seed makes.
It is provisioned with the seed, by the operator, and rotated with the seed and `AGENT_HUB_HUB_KEY_ID`; each row stores the key ID its MAC was made under.
After a rotation no stored MAC verifies: the job rebuilds every row right after the start, and until it has, a decision that meets such a row checks the record in the request, as before this decision.
A rotation is a planned act of the operator; the requests of that window are measured and named in the hub call inventory like every other request.

### 5. What stays in the request

The decision reads at selection time, never from a row: the session's device's eligibility for the owners (`agent_hub.credentials.eligibility.eligible_owners`), the placements on each candidate, the limits that hold for the session only (a refused model, a refusal of the device's runner), the probation of a record, and the token files of the device.
The membership and the admin role a release depends on enter the row's versions through the organization's log head, and the release rule is judged again when it moved.
The selection figure, the release of a used-up subscription and the deferral are computed from the row's windows and limit with the request's time (`product`, `quotas.subscription_state`), so a window that resets needs no rebuild.
The decision log keeps every candidate as before (`hub.access_decision`).

### 6. Rule E-66

The table holds derived rows only: computed from records, uses, readings, needs, limits and logs, holding nothing the hub received.
A rebuild overwrites a row and removes the row of a release that no longer exists (owner's decision of 2026-12-22).
No record, release, reading, need, limit, log entry, decision or usage row is deleted or overwritten by this decision.
The backup excludes both tables with that reason (`agent_hub.backup.tables.EXCLUDED`): a restored hub rebuilds them by its job.
Their storage bound is of the kind `entity`: one row per organization and released subscription, and one per organization.

## Consequences

- The decision reads one statement for the organization's further subscriptions instead of the release rule, the verdicts and four reads, and it checks no signature and verifies no log for a row that matches, warm or right after a restart.
- Every write that changes a candidate also writes its rows, in the same transaction; a write that releases a subscription to many organizations writes one row per organization.
- A database writer without the hub's environment can still remove or change rows; the decision then judges those candidates through the current path, so the worst effect is time, never a forged verdict.
- The figures before and after, the method and the restart the timing test uses are in the hub call inventory (V7, V33) and the pull request.

## Alternatives considered

- Storing nothing and waiting for the signature warm-up before serving (#1942 option A): no new trust in the database, but the warm case stays over the bound at 1,000 candidates; not chosen by the owner.
- A new secret of its own for the MAC: a second key to provision, keep and rotate, with no protection the derived key lacks; the seed is already the hub's own secret held the same way.
- Marking rows stale instead of removing them: the table would grow with every withdrawn release and every read would skip stale rows; the owner decided that derived rows may be rebuilt.
