# Repository access owned by the platform: implementation specification

This is the binding specification of the decided rule: what each package builds, and in which order the packages are safe.
It records decisions and names no dates; until a package is deployed, the documents it changes describe the built state.
Rule: E-103 in `docs/platform/KONZEPT.md`; decision record: `docs/platform/adr/3765-the-platform-decides-who-reaches-a-repository.md`.
What exists today and where: `docs/platform/repository-access/inventory.md`.
Which detour is closed by which package: `docs/platform/repository-access/threat-model.md`.
Statements about today were read in the code of `develop` at the commit `inventory.md` names, and name their file.
Statements that could not be checked there are marked **to verify** with the package that has to do it.

## 1. Terms and the rules that hold everywhere

| Term | Meaning |
|---|---|
| organization admin | an active row of `hub.org_member` with `role = 'admin'` (right `org:admin`, `src/agent_hub/orgs/rights.py`) |
| workgroup | a row of `hub.wg` |
| record | a row of `hub.org_repository`: one repository of one organization, keyed by GitHub's repository ID |
| assignment | an active row of `hub.workgroup_repository`: one workgroup and one record, made by an organization admin |
| reach of a task | exactly the records assigned to its workgroup |
| reach of a person | the union over the workgroups in which the person has access of their own; an organization admin reaches every record |
| subject | what the access decision is asked for: a workgroup or a person |

Rules for every package:

1. The hub decides, on its own rows, in one statement, without asking GitHub.
2. No row, no answer or an unreadable answer means no.
3. A repository a caller does not reach is answered exactly like a name that does not exist: same status, same code, same text, same steps.
4. An organization admin is never refused for good: every refusal an admin meets can be lifted by that admin in one step.
5. Every session has the reach of the workgroup of its task, also when the task owner is an organization admin.
   A request of a principal that `session_agent` (`src/agent_hub/modes/choice.py`) recognizes is judged for the workgroup, never for the person.
   An agent with full access, connected by the person or the hosted orchestrator, is judged like its person in every rule of this specification ([E-107](../KONZEPT.md#e-107), [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md)).
   So "in person" means the person or their agent with full access, and "never a session" means an agent that acts as a session without it.
6. There is no feature switch.
   Each package is active wherever it is deployed.
7. Nothing is deleted: a removed assignment, a decided request and a changed rule stay readable (ADR-111; a choice of this design where a person removes something, not a demand of E-66).
8. A removed assignment, a removed membership and a removed admin role end the access from the commit of the removal; no prepared row can prolong it (section 3.5).
9. No figure, total, count, chart or state a page shows is computed while a request is answered (E-101); section 2.17 says where each one is stored.

## 2. Data model

### 2.1 Form of the migrations

- Series `hub`; one file per step, created with `python scripts/new_migration.py hub <name> --purpose "<one line>"` (ADR-504: 14 digits of UTC time, header `-- requires: <stem>`).
- A migration on `develop` is never edited.
- Every migration is additive for the hub version before it, so the previous code runs on the new schema.
- Grants: `REVOKE ALL ON hub.x FROM PUBLIC; GRANT SELECT, INSERT, UPDATE ON hub.x TO {writer};`, without `DELETE` unless named below.
- History: `AFTER UPDATE OR DELETE … EXECUTE FUNCTION hub.keep_row(…)` with the arguments named per table (`20261210092540_row_history`, `20261212095639_row_history_bumps`).
- IDs of organizations, workgroups, tasks, sessions, operations and people are plain `uuid` columns without a foreign key, as the newer tables of the hub do it (`20261214110324_core_pulls`); foreign keys stay between the tables of this feature.
- Every new table is entered in `src/agent_hub/storage/bounds.py`, `src/agent_hub/storage/history.py`, `src/agent_hub/backup/tables.py`, `e2e/platform/checks/hub_columns.py` (ADR-046) and `docs/platform/spec/02-data-model.md`.

In the tables below "kind" says what a column is for.
A default of "none" means that the writer always gives the value.

### 2.2 `hub.org_repository`: the records (RA-01)

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `id` | key | `uuid` | NOT NULL | none | PRIMARY KEY (UUIDv7) |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `github_id` | external key | `bigint` | NOT NULL | none | `CHECK (github_id > 0)` |
| `full_name` | copy of GitHub's name | `text` | NOT NULL | none | lower case, `owner/name` form of `hub.core_repo.full_name` |
| `private` | copy | `boolean` | NOT NULL | none | GitHub's `private`; an internal repository counts as private |
| `archived` | copy | `boolean` | NOT NULL | `false` | |
| `parent_github_id` | copy, of a fork | `bigint` | NULL | none | `CHECK (parent_github_id > 0)`; NULL: no fork, or not reported yet |
| `owner_github_id` | copy, the account that owns it | `bigint` | NULL | none | `CHECK (owner_github_id > 0)`; NULL: not reported yet |
| `installation_id` | copy | `bigint` | NULL | none | the installation that reaches it; NULL for `source` other than `installation` |
| `source` | state | `text` | NOT NULL | none | `CHECK (source IN ('installation','public','account'))` |
| `first_seen_at` | time | `timestamptz` | NOT NULL | none | |
| `facts_at` | time of the newest fact taken | `timestamptz` | NOT NULL | none | an older fact never overwrites a newer one |
| `unreachable_at` | state | `timestamptz` | NULL | none | the connection no longer reaches it |
| `gone_at` | state | `timestamptz` | NULL | none | deleted at GitHub |
| `aside_at` | state | `timestamptz` | NULL | none | put aside by an admin |
| `aside_by` | person | `uuid` | NULL | none | `CHECK ((aside_at IS NULL) = (aside_by IS NULL))` |
| `state` | the state admins see | `text` | NOT NULL | `'new'` | `CHECK (state IN ('new','assigned','aside','unreachable','gone','fork'))` |

- `source = 'public'`: a public repository outside the connection that somebody asked for.
- `source = 'account'`: a repository only a person's own account reaches, learned from the uses of section 2.7 or from the ID an admin entered (section 7.3).
- `state = 'fork'`: a fork the platform writes through for one account, known only from the reports of section 4.2, with `source = 'account'` and no assignment.
  `CHECK (state <> 'fork' OR (parent_github_id IS NOT NULL AND owner_github_id IS NOT NULL))`.
  It is not "new", sends no notification and is shown to admins only; an assignment makes it `assigned` like any other record.
- `state` is written in the transaction of the change it follows from (a fact of GitHub, an assignment or its end, putting aside), so no request derives it.
- Indexes: `UNIQUE (org_id, github_id)`; `UNIQUE (org_id, full_name) WHERE gone_at IS NULL AND unreachable_at IS NULL`; `(org_id, first_seen_at DESC, id DESC)`; `(org_id, state, first_seen_at DESC, id DESC)`.
- History: `hub.keep_row('org','org_id','id','','','','facts_at')`.

### 2.3 `hub.org_repository_name`: names over time (RA-01)

GitHub redirects an old name, so an operation may name one.

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `repository_id` | reference | `uuid` | NOT NULL | none | `REFERENCES hub.org_repository(id)` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `name` | name, lower case | `text` | NOT NULL | none | form of `full_name` |
| `since` | time | `timestamptz` | NOT NULL | none | PRIMARY KEY `(repository_id, name, since)` |
| `until` | time | `timestamptz` | NULL | none | `CHECK (until >= since)` |

- Index: `UNIQUE (org_id, name) WHERE until IS NULL`; `(org_id, name, until DESC NULLS FIRST)`.
- A name resolves to its open row, else to the row closed last.
  A name that another repository took over therefore resolves to the new one only.
  That is the rule for a name somebody uses now; a name in a row stored earlier is resolved by the proof of section 2.14.
- `since` is the time of the oldest fact of GitHub that shows the name with this ID, never an earlier guess: the first list of RA-01, or an older stored delivery.
  The table shows what was observed and proves no continuous owner, so it resolves no older row (section 2.14).
- History: `hub.keep_row('org','org_id','repository_id,name,since','','','')`.

### 2.4 `hub.org_repository_sync`: the state of discovery (RA-01)

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `org_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY |
| `delivery_seq` | cursor into `hub.github_delivery_raw` | `bigint` | NOT NULL | `0` | `CHECK (delivery_seq >= 0)` |
| `read_at` | time of the last complete list | `timestamptz` | NULL | none | |
| `failed_at` | time | `timestamptz` | NULL | none | |
| `failure` | reason code | `text` | NULL | none | `CHECK (failure ~ '^[a-z_]{1,40}$')` |

History: `hub.keep_row('org','org_id','org_id','','','','delivery_seq,read_at,failed_at')`.

### 2.5 `hub.workgroup_repository`: the assignments (RA-02)

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `id` | key | `uuid` | NOT NULL | none | PRIMARY KEY (UUIDv7) |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `wg_id` | reference | `uuid` | NOT NULL | none | plain ID of `hub.wg` |
| `repository_id` | reference | `uuid` | NOT NULL | none | `REFERENCES hub.org_repository(id)` |
| `origin` | state | `text` | NOT NULL | none | `CHECK (origin IN ('admin','request','cutover'))` |
| `request_id` | reference | `uuid` | NULL | none | set exactly for `origin = 'request'` |
| `assigned_by` | person | `uuid` | NULL | none | NULL only for `origin = 'cutover'` |
| `assigned_at` | time | `timestamptz` | NOT NULL | none | |
| `removed_by` | person | `uuid` | NULL | none | |
| `removed_at` | time | `timestamptz` | NULL | none | `CHECK ((removed_at IS NULL) = (removed_by IS NULL))` |

- Indexes: `UNIQUE (wg_id, repository_id) WHERE removed_at IS NULL`; `(repository_id) WHERE removed_at IS NULL`; `(org_id, assigned_at DESC, id DESC)`.
- An assignment has no levels: `wg:write` on the workgroup writes, `wg:read` reads.
- A repeated assignment is a new row.
- The writer checks in the same transaction that record and workgroup belong to the same organization and that the workgroup is not archived.
- **A removal also counts for a cutover that is still to come** (section 2.9): the row with `removed_at` keeps the stable `repository_id`, so it holds after a rename too.
- History: `hub.keep_row('wg','wg_id','id','','','')`.

### 2.6 `hub.repository_revision` and `hub.repository_reach`: the prepared reach (RA-02)

`hub.repository_revision` has one row per organization.

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `org_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY |
| `revision` | counter | `bigint` | NOT NULL | `1` | `CHECK (revision > 0)` |

Statement triggers raise `revision` in the transaction of every change of `hub.org_member`, `hub.wg`, `hub.wg_access`, `hub.workgroup_repository`, and of `gone_at`, `unreachable_at` or an insert in `hub.org_repository`.
Triggers do it, not the callers, so no writer can forget it.

`hub.repository_reach` has one row per subject and is derived.

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `subject_kind` | key | `text` | NOT NULL | none | `CHECK (subject_kind IN ('workgroup','person'))` |
| `subject_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY `(org_id, subject_kind, subject_id)` |
| `everything` | state | `boolean` | NOT NULL | `false` | true for an organization admin, `CHECK (NOT everything OR subject_kind = 'person')` |
| `repository_ids` | derived list | `uuid[]` | NOT NULL | `'{}'` | sorted; empty while `everything` |
| `revision` | version | `bigint` | NOT NULL | none | the revision it was built from |
| `built_at` | time | `timestamptz` | NOT NULL | none | |

- The reach filters lists and selects the stored figures of its reader (section 2.17); the decision about one repository reads the live assignment (section 3.2).
- A row is trusted only while its `revision` equals the organization's; the statement that reads it compares both in one snapshot.
  A missing row, or a missing revision, counts as stale.
- For a list, the same statement judges a stale row from `hub.org_member` (also whether the person is an admin), `hub.wg_access`, `hub.workgroup_repository` and `hub.org_repository`.
  An assigned record that is gone or unreachable is in no list, prepared or not.
  So a withdrawal holds from its own commit, not from the next rebuild (section 3.5).
- For a person, rows of `hub.wg_access` with `inherited = true` count nothing: they exist only for admins, who have `everything`.
- Rebuild: signal `repositories.reach` after the commit, handled by the notification worker, and the job `repositories.reach` at start and every minute, as `access.candidate_rows` (ADR-1963, `src/agent_hub/models/jobs.py`).
  One transaction in `REPEATABLE READ` reads revision and sources together and writes at most 500 subjects.
- The table and the revision are derived: excluded from the backup, class `projection` in `storage/history.py`, no history trigger; the writer has `DELETE` on `hub.repository_reach` for subjects that left.

### 2.7 `hub.workgroup_repository_use`: what a workgroup uses today (RA-02)

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `wg_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY `(wg_id, name)` |
| `name` | key, lower case | `text` | NOT NULL | none | form of `full_name` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `github_id` | reported by the device | `bigint` | NULL | none | `CHECK (github_id > 0)` |
| `private` | reported by the device | `boolean` | NULL | none | |
| `wrote` | state | `boolean` | NOT NULL | `false` | a write was registered at least once |
| `first_at` | time | `timestamptz` | NOT NULL | none | |
| `last_at` | time | `timestamptz` | NOT NULL | none | |

It is filled from the reports of section 4.2 and, once, from the clear names the hub already holds per workgroup: `hub.pr_link_pull.repo`, `hub.pull_record_pull.repo`, `hub.core_pull_task.repo_id` (through the task), `hub.merge_request.repo`, `hub.merge_grant.repo`, `hub.auto_merge_order.repo` and `hub.ci_start.repo`.
A use enters the proposal by its `github_id`: the reported one, or for a clear name the one bound to its row (section 2.14); without either the entry stays unresolved and is not assigned.
Most clear names have no such ID, so the reports of the devices are the source that counts; an admin can assign an unresolved one with R4.
A fork the runner found by itself (section 4.2) is no use of its own: the use is that of its parent, so the proposal names no fork.
History: `hub.keep_row('wg','wg_id','wg_id,name','','','','last_at')`.
From RA-05 on nothing decides by it; RA-10 stops writing it.

### 2.8 `hub.wg_repository_list`: the published sealed settings (RA-03)

It follows `hub.wg_merge_constraints` (`20261219132049`, `src/agent_hub/mergepolicy/constraints.py`), which already holds protected branches, merge criteria and separate duties and stays their source.

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `wg_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `scope_seq` | version | `bigint` | NOT NULL | none | `CHECK (scope_seq >= 0)` |
| `event_id` | reference | `uuid` | NULL | none | `CHECK ((scope_seq = 0) = (event_id IS NULL))` |
| `repositories` | list, lower case | `text[]` | NOT NULL | none | `CHECK (cardinality(repositories) <= 500)` |
| `by_hand` | state: an admin entered the list, nobody opened the event | `boolean` | NOT NULL | `false` | |
| `pr_draft_default` | rule | `boolean` | NULL | none | `CHECK (by_hand OR pr_draft_default IS NOT NULL)` |
| `unsigned_commits` | rule | `boolean` | NULL | none | `CHECK (by_hand OR unsigned_commits IS NOT NULL)` |
| `fixed_tasks` | rule, `{name: task ID}` | `jsonb` | NOT NULL | `'{}'` | `CHECK (jsonb_typeof(fixed_tasks) = 'object')` |
| `published_by` | person | `uuid` | NOT NULL | none | |
| `published_at` | time | `timestamptz` | NOT NULL | none | |
| `disputed_at` | state | `timestamptz` | NULL | none | two people published different contents for one event |

A rule an entry by hand leaves NULL counts as its strict value.
A row of `hub.wg_merge_constraints` is a source only while it is **current and undisputed**: it names the newest `settings.workgroup` event, or `scope_seq` 0 without one, and has no `disputed_at`.
Otherwise its values are unknown, whatever the published list says, and section 2.10 leaves the rules undecided.
That is today's rule: the hub refuses every merge of a workgroup whose constraints are missing, stale or disputed (`kept_states` in `src/agent_hub/mergepolicy/constraints.py`).
History: `hub.keep_row('wg','wg_id','wg_id','','','')`.

### 2.9 `hub.repository_cutover_proposal` (RA-03)

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `id` | key | `uuid` | NOT NULL | none | PRIMARY KEY (UUIDv7) |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `wg_id` | reference | `uuid` | NOT NULL | none | |
| `name` | name, lower case | `text` | NOT NULL | none | `UNIQUE (wg_id, name)` |
| `repository_id` | reference | `uuid` | NULL | none | `REFERENCES hub.org_repository(id)`; NULL: no record found yet |
| `from_connection` | reason | `boolean` | NOT NULL | `false` | empty list, and the connection reaches it |
| `from_list` | reason | `boolean` | NOT NULL | `false` | named in the published list |
| `from_use` | reason | `boolean` | NOT NULL | `false` | the workgroup used it; only for a workgroup with an empty list |
| `stale_at` | state | `timestamptz` | NULL | none | no reason holds any more |
| `excluded_by` | person | `uuid` | NULL | none | |
| `excluded_at` | time | `timestamptz` | NULL | none | `CHECK ((excluded_at IS NULL) = (excluded_by IS NULL))` |
| `applied_at` | time | `timestamptz` | NULL | none | set by the cutover (section 10.3) |

- `CHECK (from_connection OR from_list OR from_use OR stale_at IS NOT NULL)`; index `(org_id, wg_id, name)`.
- A workgroup's list is in one of four states, stored in `hub.repository_cutover_count` below: `empty` (no `settings.workgroup` event, or an empty published list), `listed`, `unknown` (an event exists and nobody published it), `disputed`.
  `unknown` and `disputed` are never treated as empty.
- An entry whose name the connection does not reach gets its record (`source` `public` or `account`) from the ID a device reported (section 2.7); without a report it stays unresolved.
- History: `hub.keep_row('wg','wg_id','id','','','')`.

`hub.repository_cutover_count` holds what the page of the cutover shows per workgroup:

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `wg_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY |
| `org_id` | scope | `uuid` | NOT NULL | none | index `(org_id, wg_id)` |
| `list_state` | state | `text` | NOT NULL | none | `CHECK (list_state IN ('empty','listed','unknown','disputed'))` |
| `entries` | number of live entries | `integer` | NOT NULL | `0` | `CHECK (entries >= 0)` |
| `excluded` | number taken out by admins | `integer` | NOT NULL | `0` | `CHECK (excluded BETWEEN 0 AND entries)` |
| `unresolved` | number without a record | `integer` | NOT NULL | `0` | `CHECK (unresolved BETWEEN 0 AND entries)` |
| `built_at` | time | `timestamptz` | NOT NULL | none | |

- The job `repositories.proposal` writes it in the transaction that writes the entries of the workgroup, and R11 changes `excluded` by one in its own transaction.
- It is derived: class `projection`, excluded from the backup.
- It also has `digest`, the version of the proposal, `bytea`, NOT NULL, `CHECK (octet_length(digest) = 32)`.
  That is the hash of the source event (`scope_seq`, `event_id`), the list state, the sorted resolved repository IDs, the sorted excluded ones and the sorted unresolved names; every change of one of them is another version.

`hub.repository_cutover_confirmation` (RA-03) holds what an admin confirmed; the cutover applies this and nothing else:

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `id` | key | `uuid` | NOT NULL | none | PRIMARY KEY (UUIDv7) |
| `org_id` | scope | `uuid` | NOT NULL | none | index `(org_id, wg_id, confirmed_at DESC)` |
| `wg_id` | reference | `uuid` | NOT NULL | none | `UNIQUE (wg_id) WHERE replaced_at IS NULL` |
| `digest` | the confirmed version | `bytea` | NOT NULL | none | `CHECK (octet_length(digest) = 32)` |
| `scope_seq` | source event | `bigint` | NOT NULL | none | `CHECK (scope_seq >= 0)` |
| `event_id` | source event | `uuid` | NULL | none | `CHECK ((scope_seq = 0) = (event_id IS NULL))` |
| `list_state` | state | `text` | NOT NULL | none | `CHECK (list_state IN ('empty','listed'))` |
| `repository_ids` | what is assigned, sorted | `uuid[]` | NOT NULL | none | records, without the excluded ones |
| `excluded_ids` | what admins took out, sorted | `uuid[]` | NOT NULL | none | |
| `unresolved` | names without a record, sorted | `text[]` | NOT NULL | none | not assigned |
| `confirmed_by` | person, an organization admin | `uuid` | NOT NULL | none | |
| `confirmed_at` | time | `timestamptz` | NOT NULL | none | |
| `replaced_at` | state | `timestamptz` | NULL | none | a newer confirmation took its place |
| `applied_at` | time | `timestamptz` | NULL | none | set by the cutover (section 10.3) |

- **Why it is needed.**
  Any one person who writes in a workgroup can publish its list (R9), so without it that person would decide which repositories the workgroup is assigned for good.
- An admin confirms in person the version the page shows (R26); while the live `digest` is another one, the answer is `409 stale`, and nothing is confirmed.
  An `unknown` or `disputed` list cannot be confirmed.
- The page shows who published the list and when, what has come and gone since the last confirmation, and which entries the workgroup never used.
- A later publication, use or exclusion changes no confirmation, and the confirmation stays in force: the cutover applies the newest one, narrowed as section 10.3 says.
  No change ever requires a new confirmation; an admin may confirm the newer version, and that confirmation then takes the place of the older one.
- What is new since the confirmation is never assigned by it.
  - A repository the connection reaches for the first time after a confirmation does not enter the proposal of that workgroup, unless a task of it used the repository.
  - A repository first used after the confirmation waits for an admin's release at the cutover: the task is held with a request and goes on by itself after the release (section 4.5).
- **An assignment an admin removes is not brought back by the cutover.**
  - R5 takes the workgroup's advisory lock for requests, then its row of `hub.repository_cutover_count`, and ends the assignment.
    In the same transaction every entry of the workgroup with that `repository_id` is excluded, as R11 does, whatever name the entry has.
  - An entry the job makes later is excluded at once when the workgroup's newest row in `hub.workgroup_repository` for that ID is a removed one, unless an admin lifted the exclusion since.
  - **Between RA-02 and RA-03** the tables of this section do not exist yet, and R5 works all the same.
    It keeps the removal under the same advisory lock in `hub.workgroup_repository`, which is there from RA-02 on.
    - RA-03 creates a trigger on `hub.workgroup_repository` together with the tables: the end of an assignment locks the count row, excludes the entries and writes count and `digest` anew.
      So a removal by a hub process of the older version that still runs during the deployment excludes too.
    - The first computation of a workgroup's proposal takes the advisory lock for requests, reads the removals and writes entries, exclusions and the count row in one transaction.
    - Without a count row R26 answers `unknown` for the workgroup, so nothing can be confirmed before the earlier removals are in the proposal.
  - The cutover itself leaves out every ID whose newest row was removed after the applied confirmation, also without an entry (section 10.3).
  - An explicit R4 or R18 afterwards assigns the repository, and that assignment stays.
    To let the cutover assign it instead, an admin lifts the exclusion (R11) and confirms again.
- R4, R5, R9, R11, R18, R26, the job `repositories.proposal` and the freeze of the cutover lock the workgroup's row of `hub.repository_cutover_count` before they read or change any of this, so version and contents always fit together; before RA-03 there is no such row, and the advisory lock alone orders R4 and R5.
  R4, R5, R18 and the job `repositories.proposal` take the advisory lock for requests before it; `confirmed_at` and `removed_at` are read from the clock after the lock, so their order is the order of the transactions.
- History: `hub.keep_row('wg','wg_id','id','','','')`.

`hub.repository_cutover_state` (RA-05) says per workgroup how far the cutover is (section 10.3):

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `wg_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY |
| `org_id` | scope | `uuid` | NOT NULL | none | index `(org_id, wg_id)` |
| `state` | state | `text` | NOT NULL | `'waiting'` | `CHECK (state IN ('waiting','frozen','done'))` |
| `confirmation_id` | reference | `uuid` | NULL | none | the confirmation applied; NULL: never confirmed |
| `repository_ids` | what is assigned, sorted | `uuid[]` | NOT NULL | `'{}'` | fixed by the freeze; GIN index |
| `position` | number of IDs worked through | `integer` | NOT NULL | `0` | `CHECK (position BETWEEN 0 AND cardinality(repository_ids))` |
| `rules_version` | what the rules were computed from | `bytea` | NULL | none | `CHECK (octet_length(rules_version) = 32)`; below |
| `frozen_at` | time | `timestamptz` | NULL | none | `CHECK ((state = 'waiting') = (frozen_at IS NULL))` |
| `done_at` | time | `timestamptz` | NULL | none | `CHECK ((state = 'done') = (done_at IS NOT NULL))` |

- The state goes one way, `waiting` → `frozen` → `done`; only the job `repositories.cutover` changes it, and no route, setting or person does.
- `rules_version` is the hash of the workgroup's newest settings event and of event, contents and dispute of its rows in `hub.wg_merge_constraints` and `hub.wg_repository_list`.
  It covers what one workgroup contributes; which workgroups contribute to a repository is versioned in `hub.org_repository_contribution` (section 2.10).
- The migration of RA-05 inserts one row per workgroup that exists.
- **A workgroup without a row counts as `done`**, so one made later is decided by its assignments from its first moment, and a lost row closes and never opens.
- It is no projection and is part of the backup, because it says which workgroups the hub decides for.
- History: `hub.keep_row('wg','wg_id','wg_id','','','','position')`.

### 2.10 `hub.org_repository_rule`: rules of a repository (RA-04)

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `repository_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY, `REFERENCES hub.org_repository(id)` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `protected_branches` | rule | `text[]` | NOT NULL | `'{}'` | `CHECK (cardinality(protected_branches) <= 100)` |
| `pr_draft_default` | rule | `boolean` | NOT NULL | `true` | |
| `unsigned_commits` | rule | `boolean` | NOT NULL | `false` | |
| `passed_verdicts` | rule | `integer` | NOT NULL | `0` | `CHECK (passed_verdicts >= 0)` |
| `verdict_profile` | rule | `text` | NULL | `'review'` | `CHECK (verdict_profile ~ '^[a-z][a-z0-9_-]{0,39}$')`; NULL: an admin has to choose |
| `checks_green` | rule | `boolean` | NOT NULL | `false` | |
| `github_approvals` | rule | `integer` | NOT NULL | `0` | `CHECK (github_approvals >= 0)` |
| `separate_duties` | rule | `boolean` | NOT NULL | `false` | |
| `auto_merge` | rule | `boolean` | NOT NULL | `true` | |
| `merge_identity_id` | rule, the merge account | `uuid` | NULL | none | plain ID of `hub.credential`; NULL: none, so nothing merges by itself |
| `fixed_task_id` | rule | `uuid` | NULL | none | plain ID of `hub.task`, of an assigned workgroup (below) |
| `differences` | what the cutover carried over | `jsonb` | NOT NULL | `'[]'` | list of `{wg_id, rule, value, stops_merging}` |
| `undecided` | rules an admin has to choose | `text[]` | NOT NULL | `'{}'` | `CHECK (undecided <@ ARRAY[…])` with the names below |
| `effective_at` | state | `timestamptz` | NULL | none | NULL: a proposal that decides nothing |
| `set_by` | person | `uuid` | NULL | none | NULL: computed by the hub |
| `set_at` | time | `timestamptz` | NOT NULL | none | |

- The task of `fixed_task_id` belongs to a workgroup the repository is assigned to, and the end of that assignment empties the column.
- `undecided` holds only these names: `verdict_profile`, `fixed_task_id`, `merge_identity_id`, `protected_branches`, `passed_verdicts`, `separate_duties`, `checks_green`, `github_approvals`.
- **Unknown constraints weaken nothing.**
  When the constraints of one contributing workgroup are missing, stale or disputed (section 2.8), all six rules they hold are `undecided`, and `differences` names the workgroup and the reason.
  - While one of the six is `undecided` for this reason in an effective row, the hub refuses every merge of its own in the repository with `merge_criteria`.
    Today only the merges of that workgroup are refused.
    **In the time of the cutover stale constraints of one workgroup therefore stop the hub's merges in a shared repository for every workgroup.**
    The remedy is their publication, or one R13 of an admin; the page of the cutover names repository, workgroup and both ways.
    R13 frees the other workgroups at once, and the workgroup itself with its own `done`, because its own constraints apply until then (section 10.3).
  - It ends by itself once the workgroup's current constraints are published and undisputed: the job computes the row again, also after the cutover.
  - An admin ends it in one step with R13, which sets every rule, so nothing is refused for good (E-102).
    A person's own act on GitHub does not ask these rules (ADR-3726).
  - Without a current list the strict values of `pr_draft_default` and `unsigned_commits` count, and `fixed_task_id` is `undecided`.
- The defaults are today's (`src/agent_runner/operations/settings.py`, `DEFAULTS`; auto-merge is on and has no merge account without a row, `src/agent_hub/automerge/store.py`).
- A record without an effective row has the defaults.
- History: `hub.keep_row('org','org_id','repository_id','','','')`.

Strictness, where several workgroups differ:

| Rule | Strictest |
|---|---|
| `protected_branches` | the union |
| `pr_draft_default`, `checks_green`, `separate_duties` | `true` |
| `unsigned_commits`, `auto_merge` | `false` |
| `passed_verdicts`, `github_approvals` | the highest number |
| `verdict_profile`, `merge_identity_id`, `fixed_task_id` | no order: equal values are carried over; different ones leave NULL and are named in `undecided` until an admin chooses |

- A missing choice is safe: without a merge account nothing merges by itself, without a fixed task the controller of checks refuses it, and a merge that needs verdicts of an unnamed profile is refused.
  `verdict_profile` is undecided only where `passed_verdicts` is above 0.
- A union above 100 branch patterns is not cut: `protected_branches` is undecided, and until an admin shortens it every branch of the repository counts as protected.
- The hub's merge executor refuses every merge while `passed_verdicts` is above 0 or `separate_duties` is on, because it cannot judge either (`src/agent_hub/mergepolicy/constraints.py`).
  "The strictest wins" would therefore stop the hub's merges for every workgroup of a shared repository as soon as one of them has such a value.
  - Where the values differ and at least one workgroup has neither rule, `passed_verdicts` or `separate_duties` is `undecided`, its entry in `differences` has `stops_merging`, and the proposal says: "With this value the hub merges nothing in this repository any more, for no workgroup."
  - An admin chooses: keep the strict value, or set the value that lets the hub merge.
    The row holds the strict value until then, and the cutover waits for the choice (section 10.2).
  - Where all workgroups of the repository have such a value already, the hub merges nothing there today, and the value is carried over without a question.
  - An admin who sets one of the two rules later sees the same sentence before saving.

`hub.org_repository_contribution` (RA-04) versions which workgroups contribute to the rules of a repository:

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `repository_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY, `REFERENCES hub.org_repository(id)` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `generation` | counter of the membership | `bigint` | NOT NULL | `1` | `CHECK (generation > 0)` |
| `computed` | generation the rule row rests on | `bigint` | NOT NULL | `0` | `CHECK (computed BETWEEN 0 AND generation)` |

- Index: `(org_id, repository_id) WHERE computed < generation`.
- **Who contributes:** a workgroup that is not `done` and has the repository as an assignment or in the set its cutover assigns, and a `done` one with an assignment made after its `done_at`.
  That set is `repository_ids` of its state, or before its freeze of its newest confirmation.
  What a workgroup contributed before its `done` stays in the row.
- **Every change of an assignment raises `generation` in its own transaction**, by a trigger on `hub.workgroup_repository`: R4, R18, R5, the batches of the cutover and any later writer.
  The trigger makes a missing row, locks several rows in the order of their IDs, and runs after the one of `hub.repository_revision`.
  A freeze that comes after the first batch of rules raises it for its set too (section 10.3).
- Before RA-05 the table `hub.repository_cutover_state` does not exist, and the trigger of RA-04 always raises `generation` and makes the missing row.
  That a workgroup without a state row counts as `done` (section 2.9) holds only from RA-05 on, whose migration replaces the trigger function in the transaction that makes the state rows.
- From then on it is raised until every workgroup of the organization is `done`.
  After that the rules belong to the repository alone, and an assignment changes none of them.
- **`computed < generation` makes the effective rules incomplete**, from the commit of the assignment on.
  Until they are computed again, a merge of the hub in the repository also needs the own current constraints of every contributing workgroup; unknown ones refuse it.
  One statement reads rule, both numbers and those constraints before the merge, so there is neither a gap nor a pause of merges.
- **Computing again** is done by the job, on the signal of the assignment and before every `done`.
  - It locks the contribution rows of its batch, reads generation and constraints, writes the rules and sets `computed` to that generation.
  - Every rule takes the stricter one of the row and the new contribution, and a repository without a row gets one that is effective at once.
  - A row an admin set keeps the admin's values; what the new workgroup had stricter is named in `differences`.
    R13 itself sets `computed` to the present generation, so the admin's one step completes the rules.
  - **Lock order:** whoever writes both rows, a batch of rules or R13, locks the contribution row before the rule row, several in the order of their IDs.
    R13 makes a missing contribution row first and compares `set_at` once it holds both.
  - After a removal the values stay; only an `undecided` whose reason was the removed workgroup's unknown constraints ends.
- The migration of RA-04 makes the row of every assigned repository with `computed` 0.
- It is part of the backup.
  History: `hub.keep_row('org','org_id','repository_id','','','','generation,computed')`.

### 2.11 `hub.repository_access_request` (RA-08)

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `id` | key | `uuid` | NOT NULL | none | PRIMARY KEY (UUIDv7) |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `wg_id` | reference | `uuid` | NOT NULL | none | |
| `name` | as asked, lower case | `text` | NOT NULL | none | form of `full_name` |
| `origin` | state | `text` | NOT NULL | none | `CHECK (origin IN ('person','task'))` |
| `requested_by` | person; for a task its owner | `uuid` | NOT NULL | none | |
| `task_id` | reference | `uuid` | NULL | none | the task that asked first; set exactly for `origin = 'task'` |
| `writes` | information for the admin | `boolean` | NOT NULL | `false` | a write was asked for |
| `reason_sealed` | free text, sealed with the workgroup key | `text` | NULL | none | `CHECK (octet_length(reason_sealed) <= 8192)` |
| `state` | state | `text` | NOT NULL | `'open'` | `CHECK (state IN ('open','assigned','refused','withdrawn','lapsed'))` |
| `created_at` | time | `timestamptz` | NOT NULL | none | |
| `expires_at` | the one deadline of the request and all its holds | `timestamptz` | NOT NULL | none | `created_at` + 14 days; never moved |
| `approved_by` | person: an admin released a name without a record | `uuid` | NULL | none | |
| `approved_at` | time | `timestamptz` | NULL | none | `CHECK ((approved_at IS NULL) = (approved_by IS NULL))` |
| `decided_by` | person | `uuid` | NULL | none | |
| `decided_at` | time | `timestamptz` | NULL | none | `CHECK ((state = 'open') = (decided_at IS NULL))` |
| `repository_id` | the record the admin assigned | `uuid` | NULL | none | `REFERENCES hub.org_repository(id)`; `CHECK ((state = 'assigned') = (repository_id IS NOT NULL))` |
| `waiting` | number of operations that wait | `integer` | NOT NULL | `0` | `CHECK (waiting >= 0)` |
| `match` | what the name is, for admins | `text` | NULL | none | `CHECK (match IN ('record','similar','unknown'))`; NULL: not looked up yet |
| `match_id` | the record it names or resembles | `uuid` | NULL | none | `REFERENCES hub.org_repository(id)` |
| `github_id` | the ID an admin entered, or the hub read | `bigint` | NULL | none | `CHECK (github_id > 0)` |
| `read_at` | time of the hub's newest read of the name | `timestamptz` | NULL | none | |
| `read_outcome` | its outcome | `text` | NULL | none | `CHECK (read_outcome IN ('found','not_found','failed'))` |

- Indexes: `UNIQUE (wg_id, name) WHERE state = 'open'` (no duplicates); `(org_id, created_at DESC, id DESC)`; `(wg_id, created_at DESC, id DESC)`; `(read_at NULLS FIRST) WHERE state = 'open' AND approved_at IS NOT NULL`; `(expires_at) WHERE state = 'open'`.
- `waiting` equals the open holds of the request at every commit: whoever writes or ends a hold locks the request's row first and changes the number in the same transaction, by one per hold.
- `match` and `match_id` are written by the job `repositories.match`, on the signal of a new request or record and every minute.
- The columns from `waiting` on are returned by the admin routes alone; no answer to a requester or a device names them, and a contract test holds that.
- An admin has read access to every workgroup (ADR-058) and therefore opens the reason.
- History: `hub.keep_row('wg','wg_id','id','','','')`.

### 2.12 `hub.repository_hold`: operations that wait (RA-05)

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `operation_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY `(operation_id, request_id)`; the ID the device gave the operation |
| `request_id` | reference | `uuid` | NOT NULL | none | `REFERENCES hub.repository_access_request(id)` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `wg_id` | reference | `uuid` | NOT NULL | none | |
| `task_id` | reference | `uuid` | NOT NULL | none | |
| `session_id` | reference | `uuid` | NOT NULL | none | |
| `device_id` | reference | `uuid` | NOT NULL | none | |
| `type` | operation type | `text` | NOT NULL | none | form of `hub.operation.type` |
| `held_at` | time | `timestamptz` | NOT NULL | none | |
| `ended_at` | time | `timestamptz` | NULL | none | |
| `outcome` | state | `text` | NULL | none | `CHECK (outcome IN ('assigned','refused','lapsed','ended'))`, set exactly with `ended_at` |
| `told_at` | time | `timestamptz` | NULL | none | the session was told the outcome |

- Indexes: `(request_id) WHERE ended_at IS NULL`; `(task_id, held_at DESC)`; `(device_id) WHERE ended_at IS NOT NULL AND told_at IS NULL`.
- A hold has no deadline of its own: it ends with `expires_at` of its request, also when it joined on the last day.
- A workgroup has at most 500 open holds over all its requests, so one transaction can end them all; a further operation is refused with the text of section 7.4.
- History: `hub.keep_row('task','task_id','operation_id,request_id','','','')`.

### 2.13 Deploy targets (RA-09)

`hub.deploy_target` gains `repository_id uuid NULL REFERENCES hub.org_repository(id)`; NULL means "not named yet" and stands only on targets made before RA-09.

**The end of the unnamed state.**

- From RA-09 on no target is made without `repository_id`.
- An admin's client that opens the organization reads the bodies of the unnamed targets and names their repository; R21 and the page list what is left.
- Naming a target whose workgroup has no assignment of that repository tells the admin so, and the next rollout needs that assignment.
- An unnamed target nobody needs is retired.
- RA-10 is released only when no active target is unnamed; its migration adds `CHECK (repository_id IS NOT NULL OR retired_at IS NOT NULL)`, and from then on no rollout passes without the assignment.
- Until then an unnamed target rolls out without the check of the assignment; that detour is T24 of `threat-model.md`.

Its label, repository, environment and reader key are sealed with the key of one workgroup today (`20261219165955_deploy_mailbox`, `src/agent_hub/deploy/record.py`), so a second workgroup needs a sealed copy of its own.

`hub.deploy_target_release`:

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `id` | key | `uuid` | NOT NULL | none | PRIMARY KEY (UUIDv7) |
| `target_id` | reference | `uuid` | NOT NULL | none | `REFERENCES hub.deploy_target(id)` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `wg_id` | reference | `uuid` | NOT NULL | none | `UNIQUE (target_id, wg_id) WHERE removed_at IS NULL` |
| `epoch` | key epoch of the workgroup | `integer` | NOT NULL | none | `CHECK (epoch > 0)` |
| `sealed` | the target's body under this workgroup's key | `text` | NOT NULL | none | same bound as the target's `ct` |
| `released_by` | person | `uuid` | NULL | none | NULL: carried over by the migration |
| `released_at` | time | `timestamptz` | NOT NULL | none | |
| `removed_by` | person | `uuid` | NULL | none | |
| `removed_at` | time | `timestamptz` | NULL | none | `CHECK ((removed_at IS NULL) = (removed_by IS NULL))` |

Index `(wg_id) WHERE removed_at IS NULL`; history `hub.keep_row('wg','wg_id','id','','','')`.

**Who seals a copy.**
Only the client of an organization admin writes a copy, because an admin reads every workgroup (ADR-058) and so holds the clear content and the key of each released workgroup.
A released workgroup does not seal its own copy: the hub cannot open a copy, so it could not tell that a member had changed the repository or the environment in it.
The hub checks what it can see: the right, the live target, the assignment, and that the epoch is the workgroup's current one.
It opens no copy and compares no contents.

- **A target changes.**
  The sealed body of a target never changes, as today (`src/agent_hub/deploy/targets.py`).
  A change is a new target: the admin's client creates it, writes a copy for every workgroup the old one is released to (R22), and only then retires the old one.
  When the client stops in between, the old target still works everywhere, and the page of the repository shows both with their releases.
- **A workgroup key rotates.**
  Only that workgroup's copy is concerned.
  It stays valid, and whoever holds the older epoch still opens it; a member who joined later may not hold that epoch.
  So the client of an admin seals it again with the current epoch: in the same step when an admin's client rotates the key, otherwise the next time an admin's client opens the organization, as that client already catches up on missing key wraps.
  R22 then ends the row with the older epoch and inserts the new one in one transaction; the older row stays readable (E-66).
  Until then R21 and the page show the copy as "sealed with an older key", and rollouts go on.
- **What this does not take back.**
  Someone who left the workgroup may have kept what the old copy held, the reader's private key included.
  Sealing again does not change that; only a new target with a new reader key does, and the page offers it to the admin after a removal.

### 2.14 Columns added to existing tables

Each is `repository_id`, a reference, `uuid`, NULL, default none, `REFERENCES hub.org_repository(id)`, filled by the proof below and written by every new row:

| Table | Index | Package |
|---|---|---|
| `hub.core_repo` | `(repository_id) WHERE unlisted_at IS NULL` | RA-01 |
| every table that refers to `hub.core_repo` by `repo_id` | none of its own; reads go by `repo_id` as today | RA-01 |
| `hub.pr_link_pull` | `(repository_id, number)` | RA-06 |
| `hub.merge_grant` | `(org_id, person_id, repository_id, base) WHERE revoked_at IS NULL` | RA-06 |
| `hub.merge_request` | `(repository_id, state)` | RA-06 |
| `hub.auto_merge_order` | `(repository_id, base) WHERE ended_at IS NULL` | RA-06 |
| `hub.ci_start` | `(repository_id, number)` | RA-06 |
| `hub.merge_operation`, `hub.workflow_run_request`, `hub.workflow_run_outside`, `hub.orchestrator_lead` | `(repository_id)` | RA-06 |
| `hub.core_merge_rule` | `UNIQUE (org_id, repository_id, base) WHERE repository_id IS NOT NULL AND superseded_by IS NULL` | RA-06 |
| `hub.pull_record_pull` | `UNIQUE (org_id, repository_id, number) WHERE repository_id IS NOT NULL AND superseded_by IS NULL` | RA-06 |
| `hub.pull_record_pull` | `(superseded_by) WHERE superseded_by IS NOT NULL` | RA-06 |
| `hub.pull_record` | the unique indexes of bound records (below) | column RA-01, indexes RA-06 |
| `hub.release_request`, `hub.release_fact`, `hub.release_overview`, `hub.release_exception` | `(repository_id)` | RA-06 |
| `hub.person_act` | `(repository_id, number, created_at DESC, id DESC)` | RA-06 |
| `hub.audit` | `(org_id, repository_id, seq DESC) WHERE repository_id IS NOT NULL` | RA-07; new rows only |

The columns marked RA-06 are added and filled with RA-05 and decide from RA-06 on, so what stays unresolved is seen and settled before it has an effect.
Those that refer to `hub.core_repo` by `repo_id` are only filled from RA-01 on and decide from RA-06 on too: until then every statement reads by `repo_id` or name as today, and an empty column changes no answer.

**How a stored row gets its `repository_id`.**
A name alone proves nothing, because a repository can be renamed and another one can take its old name.
A row is resolved only by an immutable repository ID of GitHub that is **bound to the row itself**, by one of these:

- the row holds the ID (`github_id`, or `repository_id` since the column exists);
- the row refers by key to a stored object that holds the ID and never changes it: the webhook delivery of exactly the event that wrote the row, or a row that is itself keyed by the ID.

Nothing else is a proof, however likely it looks:

- **The same name with the same ID before and after the row** proves no owner in between: a rename, a use of the name by another repository and the way back can all happen unobserved.
- **The same number and head of a pull request** are not unique: a fork or a copy can hold the same commit under the same number.
- **`hub.core_repo.github_id`** is overwritten by every read with the ID the name has then (`src/agent_hub/pulls/store.py`), so a row that refers to such an entry by `repo_id` is not resolved by it.

Everything else is **ambiguous**:

- The row keeps `repository_id` NULL, grants nothing and is shown to organization admins only; no later rename, read or new record resolves it by its name or number.
  Pure copies of GitHub are replaced instead of resolved (below).
- **What restricts keeps restricting.**
  An `off` on a link that is not resolved holds every pull request with that number in each repository that bears or bore the name.
- **Of an ambiguous merge rule only the restrictive parts hold**, for its base branch in each repository that bears or bore the name (`hub.core_merge_rule`, `src/agent_hub/automerge/mergerules.py`):
  - `merge_after` `both` and `release_gate`, and `repair_ignores` true, hold, also beside a looser rule that is bound to the repository, unless an admin set that one after answering "none of these" (below).
  - `merge_after` `review1` grants nothing, because it lifts the condition of Review 2.
    The default `both` applies until R28 names the repository, or an admin sets a rule for it anew.
- R27 lists the ambiguous rows that would have an effect: open merge grants and merge orders, merge rules, links with a setting, and links, records and task links of a pull request not known as merged or closed.
  With R28 an admin says which repository was meant, among those that bore the name; who set the row stays as it was, and the answer is audited.
  One request settles up to 50 rows, because most rows from before RA-05 hold no ID.
  Otherwise the grant is ended or set anew by the people who may do so today; a new row holds the ID.
- **"None of these" is an answer too**, because the repository that was meant may never have been observed under the name.
  The row then counts as **settled**: it keeps `repository_id` NULL and leaves the list of R27.
  - It grants nothing, for good.
  - What it restricts stays: an `off` and the restrictive parts of a merge rule go on holding for every repository that bears or bore the name.
    An admin can always lift that: for a merge rule by setting the rule of the repository and base anew after the answer, for an `off` by naming the repository with R28 and changing the setting there.
    Setting it anew writes a row of its own that is bound to the repository, and never the ambiguous one, which goes on holding for every other candidate (below).
  - A record, a task link or a link without an `off` counts for no repository any more.
    A pull request that is still open then needs a new review or a new link, and the page says so before the admin answers.
  - A later R28 that names a repository replaces the answer.
- RA-06 is released only when no open merge grant, open merge order or merge rule is ambiguous and not settled, and no `off`, record or task link of a pull request that is not known as merged or closed (section 10.1).
  So an admin has seen every row that rests on a name whose earlier owner nobody observed, and no review, to-do or responsible task silently drops out with RA-06.
  Every such row can be settled in one step, so RA-06 never waits for a repository nobody knows.

`hub.ambiguous_repository_none` (RA-05) holds the answers "none of these":

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `kind` | key | `text` | NOT NULL | none | one of the kinds of R27 |
| `key` | key of the row | `text` | NOT NULL | none | PRIMARY KEY `(kind, key)` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `answered_by` | person, an organization admin | `uuid` | NOT NULL | none | |
| `answered_at` | time | `timestamptz` | NOT NULL | none | |
| `replaced_at` | time | `timestamptz` | NULL | none | a later R28 named a repository |
| `claims_wg_id` | reference | `uuid` | NULL | none | the workgroup whose claims the answer releases |
| `claims_head` | value | `text` | NULL | none | the head of these claims |
| `claims_runs` | value | `text[]` | NULL | none | `first`, `second` or both, as in `hub.review_claim.run` |
| `claims_tags` | value | `text[]` | NULL | none | their tags; NULL: by workgroup, head and run alone |
| `claims_released_at` | time | `timestamptz` | NULL | none | only for the kind `record`; NULL: the job below still has to release claims |

The columns `claims_*` are the selection of the claims, written once with the answer and never changed or computed again; only `claims_released_at` is set later.
`claims_wg_id`, `claims_head` and `claims_runs` are filled for a record that is a review, and for a row of `hub.pull_record_pull`.
For a record of another kind they are NULL, and `claims_released_at` is set with the answer.

Index `(answered_at, key) WHERE kind = 'record' AND claims_released_at IS NULL AND replaced_at IS NULL`, for that job.

An answer applies only while the row it names has `repository_id` NULL; every statement that reads it checks both.
R28 sets `replaced_at` in the transaction that names the repository; from then on the row is `resolved`, and "none of these" is refused for it.
"None of these" for a row that has this answer already changes nothing, neither `answered_at` nor the selection.
`answered_at` is read from the clock after the locks of R28 (below), so it is not older than a claim that was committed while R28 waited.
History: `hub.keep_row('org','org_id','kind,key','','','')`.

**The key of `hub.core_merge_rule`** is `(org_id, repo, base)` today, so a rule set anew would overwrite the ambiguous row for every candidate.

- With its column the table gets a key of its own, `id`, `uuid`, NOT NULL, filled for the existing rows; its history goes by `id`.
  It also gets `superseded_by`, a reference to a row of the same table, `uuid`, NULL, default none; a bound row without it is **active**.
  Beside the key stand `UNIQUE (org_id, repository_id, base) WHERE repository_id IS NOT NULL AND superseded_by IS NULL` and `UNIQUE (org_id, repo, base) WHERE repository_id IS NULL`.
- From then on `PUT /v1/orgs/{org}/merge-rules` changes the active row of the repository and base or makes it, and never touches an ambiguous or superseded one.
  It resolves the name it is given by section 2.3, never by the ID of an entry of `hub.core_repo`, which can be stale (below).
  It finds that row by `repository_id`, so after a rename it is the row that still carries the old name in `repo`.
  Every save therefore also writes the present name of the repository, `full_name` of its record, to `repo`, in the same transaction and under the same locks.
  Where nothing but the name differs, it writes the name alone; `set_by` and `set_at` stay.
- **A renewal is always stored.**
  Today a save writes nothing when it names the default and no row exists, or when no value changes (`_write` in `src/agent_hub/automerge/mergerules.py`).
  That stays, except where an ambiguous rule, settled or not, holds for the repository and base: there every save writes the active row with a new `set_by` and `set_at`, also with the default or the same values, and is audited.
  Without that an admin could not lift the ambiguous rule by confirming the values that hold already.
- **The limit of 100 rules** (`RULES_MAX`) stays.
  Today it counts every row of the organization; from then on it counts the active rows whose values are not the default, and a save is checked when it adds one.
  - Ambiguous, settled and superseded rows do not count, and neither does a row with the default values, which only records the renewal.
    So an ambiguous rule can always be lifted by setting the default, also at the limit; other values need a free place, as any new rule does.
  - The limit never refuses R28.
    No new ambiguous rule arises after RA-05, so R28 can add at most the ambiguous rules of that day, themselves at most 100.
    The statements that read all rules of an organization name every active one that is not the default, at most 200, and are measured with that number.
  - **Rows with the default values can grow in number**, because the hub deletes no rule and the base is any branch name; so no statement ever walks them.
    The count and every list read the partial index `(org_id, repository_id, base)` of the active rows whose values are not the default.
    Whether a repository and base has a row with the default values is one lookup by the unique key of the active rows.
    The answer of the route names no rule with the default values: it says the same as no rule.
- **R28 names a repository that already has an active rule for the base.**
  Both rows are then bound, and the one with the later `set_at` is active, at the same time the one with the higher `id`; the other one gets `superseded_by`.
  So the newer decision of an admin stays, whichever row was named first.
  A superseded rule neither allows nor restricts anything, keeps its values for the history, and the answer of R28 names it.
- **One lock for both.**
  R28 with a merge rule and every save take the organization's advisory lock of new rules first (`_NEW`, key 1153), before they read a rule; today a save takes it only for a first row.
  So no save makes an active row between the check of R28 and its write.
- Until RA-06 the readers still start from an entry of `hub.core_repo` or from a name, and find the rule in two steps.
  - **First the repository ID.**
    A reader that has only a name resolves it by section 2.3.
    One that has an entry compares the ID of the entry with the one its name resolves to:
    - both are the same, or only one of them is there: that ID counts, for the rule alone;
      it proves nothing about the pull requests the entry holds;
    - they differ: the ID of the entry is stale, and the entry counts as one without a known ID until GitHub's next read of it.
  - **Then the rule:** the active row with this `repository_id` and the base, whatever its `repo` says.
    A bound row of another repository that carries the same name is never read.
  - The ambiguous row of the name is read only where there is no such bound one.
- **An entry of `hub.core_repo` does not follow a rename**, today and with this rebuild (`src/agent_hub/pulls/sync.py`).
  It stands for a name of `core_repos.json`, of an alias or of the overview setting, and the reader stores GitHub's ID and facts there, never another name.
  - Until somebody changes that list, the entry keeps the old name and its `repository_id`, so the rule goes on holding for its pull requests, for example a release gate on `main`.
  - When the list names the new name, the sync ends the old entry (`unlisted_at`) and makes another one, or lists an earlier one of that name again (below).
    A new entry has no `repository_id` before its first read; until then its name leads to the rule, because the record has the new name since the rename was observed (section 7.1).
  - **An earlier entry keeps the ID of the repository that bore the name before**, and today the sync lists the newest entry of a name again whatever its ID is (`_list_repo`).
    From RA-01 on it lists an earlier entry again only on a proof: the entry has a `repository_id`, and the name resolves to the same one; the newest such entry is taken.
    In every other case, also when one of the two IDs is missing, it makes a new entry.
    So pull requests of another repository never come back under the name, and no new one takes the row of an old one with the same number.
    - An entry unlisted before RA-01 has no ID and is therefore never listed again; its stored `github_id` is no proof, because every read overwrote it.
      Its rows stay as they are for the history, and the new entry is read from GitHub like any newly listed repository, so a pull request that is still open needs its reviews anew.
    - An alias without a repository has no name and never held a pull request; its entry is listed again as today.
    - **What restricts is not lost with the new entry.**
      Until RA-06 an `off` and an open wait for a person under an earlier entry of the name that has no ID hold for the pull request with the same number too.
      The executor finds such an `off` already, because `PULL_OFF` in `src/agent_hub/merging/requests.py` reads every entry of the name.
      RA-01 lets `PULL_OFF` and `_TAKE_BACK` in `src/agent_hub/automerge/store.py`, and `WAITS`, `LOGIN` and `_END` in `src/agent_hub/personwaits.py`, read them as well.
      So a person ends both in one step at the link, as today; from RA-06 on section 2.14 decides about an `off` without an ID.
    Where the hub learns of the other repository only later, the comparison above keeps the stale ID from counting.
  - The old name leads to the same repository until another one takes it.
    From the time the hub observes that, the comparison above finds the ID of the old entry stale; with its next read GitHub answers another ID, and the hub ends the entry (below).
  - Where no ID is known, the hub does not know the rule and merges nothing there itself until the read.
    An admin's own merge and a person's own act on GitHub stay open meanwhile, so nobody has to wait for the read (E-102).
- From RA-06 on `(org_id, repository_id, base)` of the active rows decides, together with the restrictive parts of ambiguous rows.

**A review that replaces a settled one.**
Today `hub.pull_record` holds one review per pull request, head and run (`pull_record_review`, and `pull_record_outside_review` outside the core repositories).
A second one is found by `REVIEW_RECORDED` or dropped by `ON CONFLICT … DO NOTHING` (`src/agent_hub/records/store.py`), so a record settled with "none of these" would keep its replacement out for good.
From RA-06 on only bound reviews take a place:

- **Core repositories:** `UNIQUE (repository_id, number, head_sha, run) WHERE kind = 'review' AND repository_id IS NOT NULL AND superseded_by IS NULL` takes the place of `pull_record_review`.
- **Outside them** a review hangs on its row of `hub.pull_record_pull`, which gets `repository_id`; its reviews follow it, and R27 and R28 name that row, kind `record`.
  - Its key `(org_id, repo, number)` becomes `UNIQUE (org_id, repo, number) WHERE repository_id IS NULL`, beside the one by `repository_id` above, which also asks for `superseded_by IS NULL`.
  - A new record finds the bound row by `(org_id, repository_id, number)`, so it has another `pull_id` than the settled one, and `UNIQUE (pull_id, head_sha, run)` stays as it is.
  - **A review never makes the bound row**, as today, and nothing in it is copied from the ambiguous or settled one: neither the task nor the head.
    Only these make or change it, each with the ID of the repository that the decision checked and with the task it is for:
    - the registration of `github.create_pull_request`, `github.push` or `github.rebase`, the three that write it today (`src/agent_hub/contexts/involvement.py`, `src/agent_hub/records/outside.py`);
    - a new link of the pull request to a task, which names repository ID and number; its head is the one GitHub answers for that ID, and before that answer there is no row.
  - The checks of today then run against the bound row alone (`src/agent_hub/operations/review_records.py`).
    Without one the reason is `not_core`: the verdict is accepted without a record and the review stays a comment.
    For a session of another task than the row's it is `other_task`: the verdict is accepted without a record and names the row's task, and no comment takes its place.
    A task an admin of the organization owns gives the record of the row all the same ([ADR-4405](../adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md)).
    A verdict that names another head than the row's is taken when a proven read of its session named that head; else it waits for a read the hub makes anyway, until its first repetition at or after three minutes.
    It is refused with `stale_head` when that read names another head, and with `head_not_seen` when nothing named the verdict's.
    `not_kept` and `not_reviewer` stay reasons of the core repositories only.
- The insert names exactly the columns and the condition of its index as conflict target, and the lookups for a duplicate and for the counts of a head use the same condition.
  So an ambiguous or settled review is never found as a duplicate, and a second bound one is refused as today.
- The indexes of the other kinds with a key of repository, number and head (`carried_review`, `closing`, `release`, `local_ci`) and `hub.pull_record_comparison` change in the same way.
- "None of these" for a record also releases live rows of `hub.review_claim` without `repository_id`, so no claim of the settled review holds a new review comment back.
  A comment that stands on GitHub already goes on counting as posted (`src/agent_hub/operations/reviews.py`).
  - They are found by workgroup, tag, head and run, the first columns of `review_claim_live`; a claim of another pull request with the same head has another tag and stays.
  - In a core repository the tags are those of the links of this pull request in the workgroup of the record.
  - Outside them no table ties the row to a tag for every organization.
    So `hub.pull_record_pull` gets `epoch`, `integer`, and `tag`, `text`, both NULL, default none, `CHECK ((epoch IS NULL) = (tag IS NULL))` (RA-05).
    The registration that writes the row names both already (`register` in `src/agent_hub/contexts/involvement.py`) and from then on keeps them with the row's `wg_id` and head; a link that makes the row does the same.
  - **Where no tag is known**, in a row from before RA-05 or a record without a link, or where the workgroup has a newer epoch than the tag, the claims are released by workgroup, head and run.
    The index `hub.review_claim (wg_id, head, run) WHERE released_at IS NULL` (RA-05) finds them.
    This can release a claim of another pull request with the same head too; the worst case is one more review comment, never a missing one, and no merge rests on a claim.
    The admin has nothing more to do, and no new head is needed.
  - Head and run are those of the record; for a row of `hub.pull_record_pull` they are its head at the time of the answer and both runs.
  - R28 decides all of this once, under its locks, and stores it with the answer (`claims_*` above).
    A later push, link or epoch changes nothing in it.

**A later R28 for a review that was replaced meanwhile.**
`hub.pull_record` and `hub.pull_record_pull` get `superseded_by`, a reference to a row of the same table, `uuid`, NULL, default none (RA-05).

- **R28 takes every lock before it handles the first item**, always in this order:
  1. the organization's advisory lock of new merge rules, when an item is a merge rule;
  2. one advisory lock for every pull request the request names a repository for, sorted by `(repository_id, number)`;
  3. the claim lock `core_pull_claimed:<repo_id>` of every entry of `hub.core_repo` whose pull requests the next step locks, in the order of the lock keys;
  4. the rows of these pull requests and of those the items hang on now: first `hub.core_pull` by `(repo_id, number)`, of every entry the repository has or had, then `hub.pull_record_pull` by `id`;
  5. the rows of the items by kind and key, then the organization's advisory lock of stored answers, shared, then these answers in `hub.ambiguous_repository_none` by kind and key;
  6. the live rows of `hub.review_claim` that any item releases, by tag or without one, all in one statement `ORDER BY operation_id LIMIT 500 FOR UPDATE SKIP LOCKED`; the job below releases what is left.
- The claims come last because the head and the tag they are found by stand in the rows locked before.
- **R28 never waits for a claim**, because the order alone would not be enough.
  The hub also releases claims itself when operations end (`release_ended` in `src/agent_hub/operations/reviews.py`).
  The job `operations.expire` and the sweep of a failed device (`src/agent_hub/failover/sweep.py`) release several in one transaction, in the order of `created_at` of their operations.
  - Whoever holds a claim locked is releasing it, so R28 leaves it out.
    If that transaction is rolled back, the claim is live again, and it is not certain that anybody repeats a request that failed.
  - **So a stored answer is work until its claims are released.**
    R28 stores "none of these" for a record with `claims_released_at` NULL, in its own transaction; no second step has to be queued, and a stop of the hub loses nothing.
    The outbox is no place for it, because it only takes what devices push (`src/agent_hub/outbox/process.py`).
  - The job `repositories.claims` runs every 5 seconds and reads, without a lock, at most 50 such answers that are not replaced, by `answered_at` and key.
    Each pass goes on after the last answer of the one before and begins with the oldest again after the newest or a restart of the hub, so answers that cannot be finished yet hold no others up.
    - **Each answer is a transaction of its own.**
      It tries the organization's advisory lock of stored answers, exclusive, then locks the one answer `FOR UPDATE SKIP LOCKED` and checks again that it is open and not replaced.
      Where it does not get one of the two, it leaves the answer to a later pass.
      It releases at most 100 claims and reads by the indexes of `hub.review_claim`, so it ends within 20 ms; an answer with more claims goes on in the next pass.
    - It takes the selection from the stored answer alone and reads neither the record, the row of the pull request, a link nor an epoch.
      So a push after the answer, which moves the head of the row, hides no claim from it.
    - It releases the live claims of this selection with the statement of step 6 and its own limit, but only those with `created_at` not after `answered_at`.
      `created_at` is the time the registration of the claim began, not the time it committed.
      So a claim whose registration began after the answer stays, and one that began before it and committed after it is released too.
      The harm is at most one more review comment.
    - It sets `claims_released_at` once a read without a lock finds no live claim of the same selection and time; otherwise a later pass tries again.
      A claim that began before the answer and commits only after that stays live until its own operation ends, as any claim does.
    - It waits for no lock, and running it twice changes nothing.
    - **R28 waits for one such transaction at most**, however many items it has.
      It can wait only for the shared lock; once it has it, the job takes no further answer of the organization until R28 ends, and two requests R28 share the lock.
      No cycle can arise, because the job waits for nothing.
- The claim lock comes before the rows because the close or reopen of a task takes it first and then updates the rows of `hub.core_pull`, as does every writer that goes through `lock_claims` (`src/agent_hub/pulls/tasks.py`).
- A new record, and a registration or link that makes or changes a bound row of `hub.pull_record_pull`, take the second lock for their one pull request before the row they lock today.
  So they meet R28 there also when the repository has two list entries or the bound row does not exist yet.
- R28 never waits for the audit lock, because a registration holds it while it waits for the row of a pull request.
  Its audit rows, action `repository.resolve`, go the way of `src/agent_hub/audit/readwait.py`, as those of a saved merge rule do.
  The migration of RA-05 that makes `hub.ambiguous_repository_none` admits them in the check `audit_read_wait_action_check` of `hub.audit_read_wait`: the action, and the write log's rows of the route of R28.
  With it the action joins `ORDERED` and the route joins `ROUTES`, as `20261227090552_core_merge_rule` did for `org.merge_rule`.
- `hub.pull_record` and `hub.core_pull_task` refuse every change today (`pull_record_no_change`, `core_pull_task_no_change`), and the hub may only read and insert there.
  RA-05 lets exactly `repository_id`, and `superseded_by` of `hub.pull_record`, change once from NULL to a value, by the trigger and by a right on these columns alone; everything else stays refused.
- With the locks held, the rows are handled in the order of their time and ID, whatever order the request has.
- Is the place free, the row gets `repository_id` and counts from then on.
- Is it taken, the row gets `repository_id` and `superseded_by`, and the review that holds the place goes on deciding.
  The later one is never dropped, and its facts never change; the answer names it.
- Until RA-06 the reviews are read and counted by the keys of today, and R28 only fills the two columns.
  Before RA-06 makes the new indexes, its migration applies the same rule, with the locks in the same order, to bound reviews that share a place through two list entries: the older one keeps it.
- A superseded review grants nothing, but its merge blockers still count for its head, because what restricts keeps restricting; a new head ends that.
- **Outside the core repositories no review moves**, because one row of `hub.pull_record_pull` can hold a history of any length.
  R28 writes `repository_id` and `superseded_by` on that one row, and its reviews keep their `pull_id`.
  - `superseded_by` always names the active row, which never becomes superseded itself, so there is one step and no chain.
  - The reviews of a head are read through the active row and the rows that name it: the index `hub.pull_record_pull (superseded_by) WHERE superseded_by IS NOT NULL`, then `pull_record_outside_head` for each.
    A repository has at most one such row per name it bore and number, and only the active row's head is read, so the length of the history does not matter.
  - For a head and run the review of the active row decides; is there none, the oldest one of the superseded rows by time and ID does.
    The merge blockers of all of them count, and so do their open to-dos.
  - The lookup for a duplicate reads the same rows under the lock of the pull request, so a new review at a head and run that already has a deciding one is refused as today.
  - Task and head of a superseded row decide nothing any more; those of the active row do.
  - **Every reader follows this from RA-06 on**: it leaves superseded rows out (`superseded_by IS NULL`) and reads reviews and blockers of the active row together with those of the rows that name it.
    - Blockers per run: `BLOCKERS_1` and `BLOCKERS_2` in `src/agent_hub/records/outside.py`.
      They are the sum over all these rows, carried reviews included, and null only where none of them has a review of the run.
    - Merge: `BUILD_DUE`, `ROW` and `CANDIDATES` in `records/outside_merge.py`, the blockers in `merging/executor.py` and `OUTSIDE_PULL` in `merging/requests.py`.
    - Ready and light checks: `_COLUMNS` with `READY` and `HELD` in `records/outside_ready.py`, and the passes of `records/outside_write.py` and `records/outside_light.py`.
      They start nothing for a superseded row, but still settle what had begun before it was superseded.
    - The responsible task for the to-dos of a review: `RESPONSIBLE_OUTSIDE` in `records/review.py`, which `_responsible_beyond` reads.
      It names the task of the active row, never that of a superseded one.
    - The wait for a person: `WAITS`, `LOGIN` and `_END` in `src/agent_hub/personwaits.py`.
      A wait hangs on the ID of a row, and one on a superseded row goes on holding the active one.
      When a person ends the wait, `_END` ends it on the active row and on all rows that name it.
    - `RESPONSIBLE_OUTSIDE` and `_END` find the row by organization, name and number today; from RA-06 on they find the active row by `(org_id, repository_id, number)`.
      `_END` has three branches today: the link's row of `hub.pr_link_auto_merge` by `repo_id`, and its row of `hub.pr_link_pull` by name, in a core repository and outside.
      From RA-06 on each of them goes by the `repository_id` of the row it starts from, and finds nothing where that is NULL.
      For a link that is ambiguous or answered "none of these" it is NULL in both rows, so a person ends no wait through that link.
      The page says so and names the new link of the pull request through which the person ends the wait, or offers to make one.
    - The rest: `BY_NUMBER`, `BY_HEAD` and their forms for several organizations in `records/outside.py`, `records/outside_read.py`, `pulls/review_carry.py`, `automerge/holds.py` and `attention/pulls.py`.
  - **The counter `open_blockers`** of the active row is the same sum for its head.
    A new review (`OUTSIDE_COUNTS` in `records/store.py`) and a new head (`NOTE` in `records/outside.py`) compute it over all these rows; today both read only the reviews of the row itself.
    R28 computes it anew when it supersedes a row, and the migration of RA-06 does so once for every active row that has superseded ones.

**`hub.core_repo.repository_id`** says which repository a list entry means now, and nothing about older rows.

- It is set only from one answer of GitHub that names ID and present name together, never from the stored `github_id` alone.
- Once set it never changes: when GitHub answers another ID for the name, the hub ends the entry (`unlisted_at`) and makes a new one.
- The same holds for an entry without `repository_id` whose stored `github_id` is another than the one GitHub answers: it ends, and a new entry gets the ID.
  The stored `github_id` can only refuse here, never prove: where it is the same, the ID says what the entry means from now on, and its older rows stay NULL.
- **Every table that refers to an entry by `repo_id` gets a `repository_id` of its own in RA-01**, NULL for every row that exists then.
  A trigger copies it from the entry when a row is inserted or its `repo_id` changes, and at no other update.
  It copies nothing while the ID of the entry is stale, that is while the name of the entry resolves to another ID by section 2.3; the row then stays NULL.
  So a row from before its entry had the ID stays NULL, also when its setting changes later, and nothing fills it from the entry afterwards.
- **Only a pure copy of GitHub can be read again.**
  These rows get the ID when the reader replaces all their values from GitHub by one full read whose answer names that ID, in the same statement:
  - `hub.core_branch`, `hub.core_pull`, `hub.core_check` and `hub.github_right`;
  - `hub.core_review` only where the row has a `comment_id`; a row with a `record_id` comes from the hub's own record;
  - `hub.core_list` and `hub.core_skip_read`, with the rows of `hub.core_list_row` and `hub.core_skip` that have no `gone_at`.

  What the hub adds to `hub.core_pull` (the responsible task, `claimed`, review counts, blockers and to-dos) is no copy of GitHub.
  Until RA-06 it is computed by `repo_id` exactly as today, whatever `repository_id` says; from RA-06 on it is computed from rows with the same `repository_id` only.
  A row GitHub no longer returns, or one a delivery or a read changes only in part, stays NULL.
  The reader reads them again in the background from RA-01 on.
- **Every other row of that time stays ambiguous**, unless its own delivery binds it: a read by today's name or number says nothing about what was decided then.
  Examples are the `off` in `hub.pr_link_auto_merge`, `hub.pull_record`, `hub.core_pull_task`, `hub.core_pull_order`, `hub.core_pull_intent` and `hub.pull_note`.
  The same holds for rows that name a repository by its name alone, such as `hub.core_merge_rule`, `hub.person_act` and `hub.auto_merge_order`.

Further rules of these columns:

- Of the other tables of `20261228123000_person_acts`, `hub.github_right` gets the column as a copy of GitHub (above), and from RA-06 on a right without it counts as not read; `hub.github_account` names no repository.
- `hub.audit` is append-only, so old rows stay without the column; it is a search column outside the hash of the row (`src/agent_hub/audit/chain.py`).
  An old row whose detail names a repository is shown to admins and to its actor only.
- `hub.task_attention` gains `repository_ids`, a derived list, `uuid[]`, NOT NULL, default `'{}'` (RA-07): the repositories of the pull requests its `category` and `reason` rest on.
  - Both are derived only from pull requests whose repository is assigned to the task's workgroup, and derived again on the signal of an assignment or its end.
  - Until then a row that names a repository no longer in that workgroup's reach counts as no row, in every statement that reads, filters, sorts or counts by it.
    The task then answers as one without an attention record, not yet as one without the pull request.
- `hub.review_claim` gains `repository_id` as above and `number`, a key, `integer`, NULL, default none, `CHECK (number > 0)` (RA-06), so two workgroups do not review the same head twice.
  - Its index is `UNIQUE (repository_id, number, head, run, defects, blocks_merge, model) NULLS NOT DISTINCT WHERE released_at IS NULL AND repository_id IS NOT NULL`.
    It keeps `model` as the live index does (`20261219191839_review_claim_model`), so a Review 2 of another known model is never refused as a repetition (ADR-1145).
  - The rule for an unknown model stays as `src/agent_hub/operations/reviews.py` has it, now per repository and number instead of workgroup and link tag.
    A live row with an unknown model holds every model, and a review with an unknown model is held by a live row of any model.
    A row whose model was never recorded (`model_read` false) stops holding a known model once its operation succeeded and the settled time has passed.
  - The advisory lock of the claim is taken on repository, number, head and run.
  - Where two workgroups already hold live rows of the same result, the backfill fills the older one and leaves the other NULL; both keep holding within their workgroup by the index of today.
- `hub.core_pull_overview` keeps its names and is resolved when it is read.
- `hub.github_delivery` and `hub.github_delivery_raw` are append-only and stay as they are.

**`repo` gives way to `repository_id` in `hub.merge_grant`** (the same for `hub.merge_request` and `hub.auto_merge_order`):

- `20261218170000_merge_requests` allowed a fixed list of eight repositories in `merge_grant_repo_check`; `20261219110644_merge_repo_scope` already replaced the list by a check of the form `owner/name`.
  No list is left in the schema, and none is added: the foreign key of `repository_id` says which repository is meant, and the reach says who may use the grant.
- RA-05 adds the column, makes every writer set it, and a job fills older rows by the proof above in batches; RA-06 makes every reader decide by it alone.
  `repo` stays filled as the name at the time of the grant, for the history; its form check stays and decides nothing.
- An open grant that holds no bound ID and that no admin settled has no effect and is listed to the admins.
- Where one person holds several open grants with the same repository, base and `release`, the one with the latest end stays (no end is the latest), and the others are revoked by the hub with an audit row each.
- RA-10 drops NOT NULL of `repo`, so new rows need no name.

NULL stays allowed for an ambiguous row.
`hub.release_request` names no repository today, because a release is always one of `DFXswiss/agent` (ADR-1821); its rows get that record.
Release facts, approvals and exceptions follow their release request.

### 2.15 Tables that replace a key of the workgroup (RA-06, RA-07)

`hub.repository_pull_merge` (RA-06): the auto-merge setting and state of a pull request, today once per link in `hub.pr_link_auto_merge` and `hub.auto_merge_state` (`20261211124936_auto_merge`).

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `repository_id` | key | `uuid` | NOT NULL | none | `REFERENCES hub.org_repository(id)` |
| `number` | key | `integer` | NOT NULL | none | PRIMARY KEY `(repository_id, number)`, `CHECK (number > 0)` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `setting` | rule | `text` | NOT NULL | `'inherit'` | `CHECK (setting IN ('on','off','inherit'))` |
| `conditions` | rule | `jsonb` | NOT NULL | `'{}'` | `CHECK (jsonb_typeof(conditions) = 'object')` |
| `set_by` | person who decided | `uuid` | NULL | none | NULL: nobody set anything yet |
| `set_at` | time of that decision | `timestamptz` | NULL | none | `CHECK ((set_at IS NULL) = (set_by IS NULL))` |
| `state` | state | `text` | NULL | none | the values of `hub.auto_merge_state.state` |
| `reason` | state | `text` | NULL | none | the values of `hub.auto_merge_state.reason`; `workgroup_off` becomes `repository_off` |
| `head_key`, `facts_key` | marks of the judged head and facts | `text` | NULL | none | checks as today |
| `attempt` | reference | `uuid` | NULL | none | |
| `refusals` | counter | `integer` | NOT NULL | `0` | `CHECK (refusals BETWEEN 0 AND 3)` |
| `updated_at` | time | `timestamptz` | NOT NULL | none | |

- **A setting always names its person.**
  `CHECK (set_by IS NOT NULL OR (setting = 'inherit' AND conditions = '{}'))`, because `set_by` and `set_at` are NOT NULL in `hub.pr_link_auto_merge` and every setting is copied there.
- **Migration.**
  "off" on any link of the pull request becomes `off`; `on` only when no link says "off".
  `conditions`, `set_by` and `set_at` come from the link that decided, the newest by `set_at` where several say the same.
  A link whose repository is not proven keeps today's row until it is, and its `off` holds meanwhile (section 2.14).
- **Double write.**
  Until RA-10 every change of `setting` or `conditions` is also written to `hub.pr_link_auto_merge` of each live link of the pull request, with its `set_by` and `set_at`, in the same transaction.
- **A link made later** gets the `off` of its pull request with `conditions`, `set_by` and `set_at`, so an `off` is never held by the new table alone (section 10.5).
  - A tag can be named in `hub.pr_link_pull` before `hub.pr_link` has it, and `hub.pr_link_auto_merge` has a foreign key to `hub.pr_link`.
    So a trigger stands on both tables, and each writes only when both rows are there.
    The one on `hub.pr_link_pull` runs after an insert and after every update of `repository_id` or `number`, because the job can fill `repository_id` later (section 2.14).
  - Both take the same advisory lock of workgroup, epoch and tag first, so of two transactions at the same time the second one sees the first.

History: `hub.keep_row('org','org_id','repository_id,number','','','','updated_at')`.

`hub.core_pull_open_repository` (RA-07): the number of open pull requests per repository of a snapshot, because `hub.core_pull_open_snapshot` keeps one total for the organization.
It is a source of the stored chart of section 2.17 and is never added up while a request is answered.

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `snapshot_id` | key | `uuid` | NOT NULL | none | `REFERENCES hub.core_pull_open_snapshot(id)` |
| `repository_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY `(snapshot_id, repository_id)`, `REFERENCES hub.org_repository(id)` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `slot` | time | `timestamptz` | NOT NULL | none | index `(org_id, repository_id, slot)` |
| `open` | number | `integer` | NULL | none | `CHECK (open >= 0)`; NULL: not counted |
| `older_24h`, `older_3d`, `older_7d` | numbers by age | `integer` | NULL | none | NULL exactly with `open` |

`hub.core_pull_open_repository_person` (RA-07): the same figures per responsible person and workgroup, because `hub.core_pull_open_person` names no repository.

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `snapshot_id`, `repository_id` | key | `uuid` | NOT NULL | none | `REFERENCES hub.core_pull_open_repository(snapshot_id, repository_id)` |
| `person_id` | key | `uuid` | NOT NULL | none | the responsible person at that time |
| `wg_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY `(snapshot_id, repository_id, person_id, wg_id)` |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `slot` | time | `timestamptz` | NOT NULL | none | index `(org_id, repository_id, slot)` |
| `open` | number | `integer` | NOT NULL | none | `CHECK (open > 0)` |
| `older_24h`, `older_3d`, `older_7d` | numbers by age | `integer` | NOT NULL | none | `CHECK` between 0 and `open` |

Both are append-only and written by the job `pulls.open_history` in the transaction of the snapshot.
`hub.core_pull_open_person` is written no more from RA-07 on; its rows stay.
The past cannot be split: the old series is shown to admins only, everybody else sees a series that starts with these rows.

### 2.16 What stays per workgroup, and what ends

- `hub.wg_hub_leads`, `hub.github_enablement`, `hub.github_default`, `hub.wg_agent_default` and the sealed links of `hub.pr_link` stay as they are: they say how, with which account and with which model a workgroup works, and open no repository.
- `hub.repo_watch` ends: nothing reads GitHub for it any more, and `hub.core_pull_overview` took its place (`inventory.md`, item 15).
  RA-06 stops its writes, RA-10 removes its routes, its rows stay.

### 2.17 The stored figures (E-101)

A shown number must lie in the database as the page shows it, and it must never contain a repository its reader does not reach.
So the hub computes every figure in the background for a **reach set**: a fixed set of repositories and workgroups.
Readers with the same memberships share a set, and a set never changes: another reach is another set.

`hub.reach_set` (RA-07):

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `id` | key | `uuid` | NOT NULL | none | PRIMARY KEY (UUIDv7) |
| `org_id` | scope | `uuid` | NOT NULL | none | |
| `digest` | hash of the three columns below | `bytea` | NOT NULL | none | `UNIQUE (org_id, digest)`, `CHECK (octet_length(digest) = 32)` |
| `everything` | state | `boolean` | NOT NULL | none | true for the one set of the admins |
| `repository_ids` | the repositories, sorted | `uuid[]` | NOT NULL | none | empty with `everything`; GIN index |
| `wg_ids` | the workgroups its reader reads, sorted | `uuid[]` | NOT NULL | none | empty with `everything` |
| `created_at` | time | `timestamptz` | NOT NULL | none | |

`hub.repository_reach` gains `reach_id uuid NULL REFERENCES hub.reach_set(id)`, written with the row by its rebuild (section 2.6).

`hub.reach_figure` (RA-07), one row per shown number:

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `reach_id` | key | `uuid` | NOT NULL | none | `REFERENCES hub.reach_set(id)` |
| `figure` | key, the name of the number | `text` | NOT NULL | none | `CHECK (figure ~ '^[a-z_]{1,32}(\.[a-z0-9_]{1,32}){1,3}$')` |
| `subject` | key, what is counted | `text` | NOT NULL | `''` | an owner, a workgroup or a filter value; `''`: all |
| `person_id` | key, a number about one person | `uuid` | NULL | none | `UNIQUE NULLS NOT DISTINCT (reach_id, figure, subject, person_id)` |
| `value` | the number as shown | `integer` | NULL | none | `CHECK (value >= 0)`; NULL: a source has no current count |
| `facts_at` | time of the oldest fact counted | `timestamptz` | NOT NULL | none | |
| `built_at` | time | `timestamptz` | NOT NULL | none | |

`hub.milestone_reach` (RA-07), what a milestone shows to the readers of a set:

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `milestone_id` | key | `uuid` | NOT NULL | none | plain ID of `hub.milestone` |
| `reach_id` | key | `uuid` | NOT NULL | none | PRIMARY KEY `(milestone_id, reach_id)`, `REFERENCES hub.reach_set(id)` |
| `state` | state | `text` | NOT NULL | none | the values of `hub.milestone_transition.state` |
| `reasons` | state | `text[]` | NOT NULL | `'{}'` | the codes of ADR-1049 section 3 |
| `reached_at` | time | `timestamptz` | NULL | none | set exactly with the state `reached` |
| `figures` | the numbers as shown | `jsonb` | NOT NULL | none | the object `figures` of the milestone's contract |
| `hidden` | the numbers as shown | `jsonb` | NOT NULL | none | the object `hidden` of the milestone's contract |
| `built_at` | time | `timestamptz` | NOT NULL | none | |

`hub.core_pull_open_day` (RA-07), the chart of the open pull requests, one row per line and day:

| Column | Kind | Type | NULL | Default | Key or check |
|---|---|---|---|---|---|
| `reach_id` | key | `uuid` | NOT NULL | none | `REFERENCES hub.reach_set(id)` |
| `person_id` | key | `uuid` | NULL | none | NULL: everybody |
| `day` | key, UTC | `date` | NOT NULL | none | `UNIQUE NULLS NOT DISTINCT (reach_id, person_id, day)` |
| `states` | state of each slot of 30 minutes | `text[]` | NOT NULL | none | 48 entries: `complete`, `partial`, `missing`, `absent` |
| `open` | points | `integer[]` | NOT NULL | none | 48 entries, NULL where the state is not `complete` |
| `older_24h`, `older_3d`, `older_7d` | points by age | `integer[]` | NOT NULL | none | as `open` |
| `built_at` | time | `timestamptz` | NOT NULL | none | |

All four tables are derived: class `projection`, excluded from the backup, with `DELETE` for the writer.
A set no reach row has named for 31 days is removed with its figures.

**The job `repositories.figures`.**

- It runs after a rebuild of the reach, on the signal of a change of a counted row (pull request, link, task, milestone, snapshot), and every minute, because the state of a milestone also changes with time.
- It works on the sets that a row of `hub.repository_reach` names, and after a change of one repository only on those that hold it.
- One transaction in `REPEATABLE READ` computes one family of figures of one set and writes only values that changed.
- Its statements read at most 1,000 repositories or 500 milestones each and stay within the default maximum like every other statement (ADR-4525).
- For a new set it builds the chart from the snapshots of the last 30 days, one day per transaction.

**What a request reads.**

1. The statement reads the reach row of its reader, compares its revision with the organization's in the same snapshot, and reads the stored figures of `reach_id` by key.
   It adds nothing up.
2. While the reach row is current, every figure is one of exactly the reader's repositories.
3. While it is stale, or the job has not built the set yet, the figure is withheld: the answer has `null` and the state `updating`, and the page shows "being updated" in its place.
   A number that still counts a removed repository is therefore never sent, and no request computes a replacement.
   This is the rule for a stored count whose reach has an older revision than the organization: it is not shown, not shown with a warning, and not corrected.
   A figure needs no revision of its own, because its set never changes; `facts_at` says how old the counted facts are.
4. For an organization admin the live role decides, so the figures of the set `everything` are served also while the row is stale.
5. The rows of a list do not wait for it: selecting stored rows is reading (E-101), so a list is filtered by S2 at once.

A change of any membership or assignment makes every reach row of the organization stale until its rebuild.
Reach and existing sets are current again within 5 seconds, and a new set has its figures within 30 seconds and its chart within 2 minutes; RA-07 measures it.

**Which figures there are.**

| Shown | Stored in | Counts |
|---|---|---|
| totals of `/pulls/summary`, `/open-counts`, `/open-list`, `/pulls` | `reach_figure`, `pulls.*` | pull requests of the repositories of the set |
| the pages of a GitHub owner | `reach_figure`, `owner.*`, `subject` the owner | the same, and lists of tests |
| `/pulls/open-history` | `core_pull_open_day` | the points of the set, for everybody or one person |
| a milestone | `milestone_reach` | its pull requests, tasks and items (below) |
| the counts over milestones | `reach_figure`, `milestones.*`, `subject` the workgroup | milestones by the state of the set |
| `/tasks/counts`, `/attention/summary` | `reach_figure`, `tasks.*`, `attention.*` | tasks of the workgroups of the set |
| `/me/tasks/counts`, `/me/attention/summary` | the same with `person_id` | the same, for one person |

- A number per repository stays where it is stored per repository today and is shown as a row.
- The points of one person count the pull requests of the person and of the person's agents, in the repositories and the workgroups of the set.
- A person without a row in a stored set has the number 0; the job writes that 0 for every person who may choose the line.
- A combination of filters for which no figure is stored gets no number: the list says only whether there are more rows.
- A count of a task's pull requests follows the reach of the task's workgroup and is stored with the task.

**Milestones.**
Today a milestone has one state for every reader, and pull requests a reader cannot read are counted in it (ADR-1049, as far as RA-07 changes it).
A state that depends on a hidden repository would reveal it, so from RA-07 on:

- figures, state, reasons and `reached_at` are those of the reader's set, computed by the one function of ADR-1049 over the pull requests whose repository is in the set, each once however many workgroups linked it;
- `hidden.prs` ends, and `hidden.tasks` stays as today, because it names no repository;
- a pull request whose repository is not resolved counts for admins only;
- the recorded transition of `hub.milestone_transition` and the milestone's own `reached_at` stay one fact over all live rows; that fact alone decides when the milestone has ended, and only readers of the set `everything` see it;
- a notification is sent with a recorded transition, and only when the state also holds within the recipient's reach; its text says only what the recipient reaches;
  while the recipient's reach is stale the hub waits for the rebuild before it judges this;
- so a person can see "reached" without a notification while a hidden pull request is still open; `threat-model.md` (T64) names what that tells.

**The gain before an admission** is no figure and is not stored: R8 selects stored assignments, and no number is shown with them (section 7.2).

## 3. The access decision

### 3.1 Interface

Module `src/agent_hub/repoaccess/decision.py` (new area `repoaccess`):

`decide(connection, *, org_id, subject, repository, action) -> Decision`

| Input | Values |
|---|---|
| `org_id` | the organization of the task or the route |
| `subject` | `Workgroup(id)` or `Person(id)` |
| `repository` | the record's ID, GitHub's repository ID or a name; a name is lowered and resolved by section 2.3 |
| `action` | `read_public`, `read`, `write`, `admin` |

| Result | Meaning |
|---|---|
| `allowed` | with record ID, GitHub ID, current name and visibility |
| `not_released` | everything else: unknown, gone, unreachable, not assigned, wrong organization, archived workgroup for a write |

- `read_public` is a read that may be satisfied by public content (section 4.3); the decision for it is `allowed` or `public`, never a statement about a record.
- `admin` (assign, set rules, decide) is allowed to an organization admin acting in person only (section 1, rule 5: their agent with full access counts as that admin, an agent that acts as a session does not).
- The visibility of a record is never part of a `not_released` answer.
- The decision is an additional condition: the right of the route (`wg:write`, `task:read`, …) is checked as today.

### 3.2 Statement S1: a workgroup and a name

```sql
WITH named AS (
  SELECT n.repository_id FROM hub.org_repository_name n
  WHERE n.org_id = %(org)s AND n.name = %(name)s
  ORDER BY n.until DESC NULLS FIRST LIMIT 1
)
SELECT r.id, r.github_id, r.full_name, r.private, w.archived_seq IS NOT NULL
FROM named JOIN hub.org_repository r ON r.id = named.repository_id
  AND r.gone_at IS NULL AND r.unreachable_at IS NULL
JOIN hub.wg w ON w.id = %(wg)s AND w.org_id = r.org_id
JOIN hub.workgroup_repository a
  ON a.wg_id = w.id AND a.repository_id = r.id AND a.removed_at IS NULL
```

It reads at most one row of each table by key and joins the live assignment, so it needs no prepared row and cannot be stale.
A caller that writes on the strength of the answer (registration, order of a token, taking of a merge request, start of a check, end of a hold) adds `FOR SHARE OF w, a`.
No row means `not_released`, whatever the reason was.

**For a person** the decision reads the role first and the workgroups only for a person who is no admin:

```sql
SELECT m.role FROM hub.org_member m
WHERE m.org_id = %(org)s AND m.principal_id = %(person)s AND m.kind = 'user' AND m.removed_seq IS NULL;

SELECT a.id
FROM hub.workgroup_repository a
JOIN hub.org_repository r ON r.id = a.repository_id AND r.gone_at IS NULL AND r.unreachable_at IS NULL
JOIN hub.wg w ON w.id = a.wg_id AND w.org_id = %(org)s
JOIN hub.wg_access x ON x.wg_id = w.id AND x.user_id = %(person)s
  AND x.revoked_seq IS NULL AND NOT x.inherited
WHERE a.repository_id = %(repository)s AND a.removed_at IS NULL
  AND (%(action)s = 'read' OR (x.access = 'write' AND w.archived_seq IS NULL))
ORDER BY a.id LIMIT 1;
```

- No active membership means `not_released`.
- The role `admin` allows `read` on every record of the organization, and `write` on every one that is neither gone nor unreachable.
- `read` needs one workgroup that holds the assignment and that the person reads with an access of their own.
- `write` needs one workgroup, not archived, that holds the assignment and in which the same person has `access = 'write'`.
  Reading in the workgroup with the repository and writing in another one allows no write.
- A caller that writes on the strength of the answer adds `FOR SHARE` to the first statement and `FOR SHARE OF w, x, a` to the second.

**For a fork the platform writes through** the assignment of its parent decides, when the fork belongs to the account that writes.
The runner reports the IDs (section 4.2), and the statement compares them with what the hub has stored:

```sql
SELECT p.id, w.archived_seq IS NOT NULL
FROM hub.org_repository p
JOIN hub.wg w ON w.id = %(wg)s AND w.org_id = p.org_id
JOIN hub.workgroup_repository a
  ON a.wg_id = w.id AND a.repository_id = p.id AND a.removed_at IS NULL
LEFT JOIN hub.org_repository f ON f.org_id = p.org_id AND f.github_id = %(fork)s
WHERE p.org_id = %(org)s AND p.github_id = %(parent)s
  AND p.gone_at IS NULL AND p.unreachable_at IS NULL
  AND %(owner)s = %(account)s
  AND (f.id IS NULL OR (f.gone_at IS NULL AND f.owner_github_id = %(owner)s
    AND COALESCE(f.parent_github_id, p.github_id) = p.github_id))
```

- The parent stands in the same request as an entry of its own, with the action the operation uses it with, and S1 decides that entry.
- For a fork GitHub has not made yet (`create: true`) there is nothing to compare: the hub runs S1 for the parent with `write`, not this statement.
- A stored owner or parent wins over the reported one: a repository the connection reaches never passes as the fork of somebody else.
- A company account's GitHub App writes through no fork (`src/agent_runner/github/fork.py`), so with such an identity no row counts.
- A registration adds `FOR SHARE OF w, a` as above; without a row the fork is judged by S1 as a repository of its own, by an assignment of its own.

### 3.3 Statement S2: the reach of a person, for a list

Every filtered list starts with this common table expression `reach(repository_id)`:

- a person whose row is current: `unnest(repository_ids)`;
- `everything` of a current row, or for a stale one the live role `admin`: every record of the organization, tested as one condition in the same statement;
- a stale or missing row: `SELECT DISTINCT a.repository_id FROM hub.wg_access x JOIN hub.workgroup_repository a ON a.wg_id = x.wg_id WHERE x.user_id = … AND x.revoked_seq IS NULL AND NOT x.inherited AND a.removed_at IS NULL`, with the active membership and the organization joined, and the record, neither gone nor unreachable.

It uses `wg_access_user` and the unique index of the assignments.
For a session the subject is its workgroup and the source is that workgroup's row.

A view of one workgroup or one task takes that workgroup as the subject, after `wg:read` or `task:read` was granted.
That also serves a support person (ADR-096): while the release lasts, they see the repositories of the released workgroup inside its own views and nothing on the routes of the organization, so the prepared reach needs no row for them.

### 3.4 Where it is called

| Place | Subject | Action |
|---|---|---|
| ask before the first GitHub request (section 4.2) | workgroup of the task | read or write by operation type |
| registration of an operation, `src/agent_hub/operations/register.py` | workgroup of the task | the same, binding |
| token minting on the hub | workgroup of the order | as the token's permissions |
| reads of the hub's mirror for an operation (section 6.2, RA-05) | workgroup of the operation | read |
| every other read of a device (section 6.2, RA-06) | the session's workgroup, without a session the workgroups of the device | read |
| merge, auto-merge, release, check start, watch, link (section 5) | section 5 | write or read |
| `GET /v1/orgs/{org}/person-acts` (RA-07) | the person | read |
| `POST /v1/orgs/{org}/person-acts` (RA-06), with the locks of section 3.5 | the person | read |
| `POST /v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release`, also as `github.release_rules` (RA-06, ADR-4767) | the person | read |
| `POST /v1/device/requests/{id}/person-act` (RA-06), the same locks, before `written_at` is set | the person of the act | read |
| `POST /v1/device/requests/{id}/github-request` (ADR-5867) | no decision: GitHub judges the person's own account, and the platform adds nothing it knows | none |
| every read route and every way out (section 6) | the person, or the session's workgroup | read |

### 3.5 A removal holds from its commit

| Removed | Why nothing gets through afterwards |
|---|---|
| an assignment | S1 joins the live row, so every later decision finds none; S2 finds a higher revision and leaves the prepared row aside |
| a membership or an access to a workgroup | the trigger raises the revision in the same transaction, and the live tables decide (below) |
| the role admin | the same: `everything` is trusted only at the current revision |
| a workgroup is archived | S1 returns it, and a write is refused |

- **After a membership or an access ended.**
  S1 for a person and S2 read `hub.org_member` and `hub.wg_access` as soon as the revision is higher.
  The right of the route is checked on the same tables, as today.
- **Between decision and commit.**
  `FOR SHARE` on a row and the update that removes it exclude each other: the removal waits the milliseconds until a registration that already decided has committed, or the registration waits for the removal and then finds no row.
  So no registration commits after a removal on the strength of an older answer.
  - Locked are the assignment, the workgroup (its archiving) and the rows that give the person the right: the membership with the role, and the access to the workgroup.
  - A registration for a task locks the membership and the access of the task's owner too, because it checks the owner's write right; a merge a person asks for locks those of that person.
  - Every writer takes the locks in the same order: `hub.org_member`, `hub.wg`, `hub.wg_access`, `hub.workgroup_repository`; a removal that touches several of them does the same.
  - A person who lost one of several ways to the repository while the statement waited gets no row; the caller then runs the statement once more before it answers `not_released`.
- **While a row is rebuilt.**
  The rebuild reads revision and sources in one snapshot.
  A removal that commits meanwhile raises the revision, so the row it writes carries the older one and is not trusted.
- **What was allowed before** and is already at GitHub is described in section 4.6.

### 3.6 How it stays within its maximum

S1 is a read by key of live rows, and S2 one of prepared rows, both in the transaction of the request; nothing waits for GitHub, for a device or for the rebuild.
A stored figure is one read by key per number shown (section 2.17).
RA-02 measures S1 and both forms of S2, current and stale, at 1,000 records, 200 workgroups and 500 people, each statement for itself, and enters the figures as ADR-1191 asks.
RA-07 measures the reads and the statements of the job of section 2.17 at the same size, with 200 reach sets, 500 milestones and a chart of 30 days.
The lock on `hub.repository_revision` serializes only changes of members and assignments of one organization, never reads.

## 4. Enforcement for tasks

### 4.1 What is there today

- The hub never sees which repository an operation names: "The hub never sees parameters" (`src/agent_hub/operations/register.py`); only some types carry a clear name (`merge_target.repo`, `ready_target.repo`, `pull_page.repo` and others).
- The device checks the sealed list (`src/agent_runner/operations/checks.py`, `operations/pipeline.py`, `github/rebase.py`, `github/repos.py`, `github/watch.py`, `github/automerge.py`, `github/stand_in.py`, `contexts/outcomes.py`).
- The device asks GitHub before it registers: `src/agent_runner/github/precheck.py` reads the repository and mints a token.
- Git transport runs on the device's runner alone, over GitHub's REST API and the smart HTTP protocol (`github/checkout.py`, `bundle.py`, `gitwire.py`, `gitsend.py`, `commit.py`, `branches.py`), never in the guest.
- The hub has no way to stop an operation it accepted.

So the hub must be asked before the first request to GitHub, and once more, binding, at the registration.

### 4.2 The ask before GitHub, and the binding check

1. After its local checks and before any pre-check, the runner calls `POST /v1/device/repository-access` (section 8, R20) with the operation ID, the session, the type and every repository the operation names (`repo`, `upstream`), each with `read` or `write`.
   A repository the runner learns only from an answer of GitHub is not among them: a fork it writes through, or the parent of a fork.
   It is asked for as soon as it is known and before the first access to it ("The fork" below).
2. The hub derives workgroup and organization from the session, never from the request, and runs S1 for each repository.
3. The answer per repository is one of:
   - `allowed`, with `github_id`, the current name and the rules of the repository;
   - `public`: only for a read; the device may read with a credential that opens no private content (section 4.3);
   - `held`, with `held_until` and `retry_after_seconds` between 1 and 60;
     the same answer stands while the hub looks up a name an admin released (section 7.3), and no device reads GitHub for the decision;
   - `refused`, with the fixed text of section 7.4;
   - `metadata`, only for a name the hub knows as a fork of an assigned repository ("A fork the session names" below).
4. The device uses `github_id` for every token it mints and compares the ID GitHub answers with it.
   A different ID ends the operation: the name moved to another repository between the two.
5. `POST /v1/device/operations` carries the same list in the clear field `repositories`, with the `github_id` and `private` the pre-check read, and the fork, if the write goes through one.
   The hub decides again in the transaction of the registration, after the right and before profile, identity and dedupe.
   From RA-05 on every type that names a repository is refused `runner_outdated` without the field, not only the `github.*` types.
   Such a type is one whose parameters in `contracts/ops/` have the field `repo` or `upstream`, the `REPO_FIELDS` the runner checks today (`src/agent_runner/operations/checks.py`).
   Besides the `github.*` types these are today `review.verdict`, `security.report`, `pull.note`, `pull.note_list`, `milestone.link_pr`, `task.capture` and `task.todo_done`.
   The hub keeps the list as a constant, and a test derives it from the contracts, so a new type cannot be forgotten.
   An empty list is accepted only for a type whose contract lets the name be left out.
6. A malformed or missing answer is no decision, and nothing is sent, as `src/agent_runner/operations/hold.py` does it.

**The fork.**
An account that may only read a repository writes through its own fork, and the session names the repository, not that fork (`src/agent_runner/github/fork.py`).
So the runner reports it, three times at most:

1. **After the routing in the pre-check**, before anything else is read from or written to the fork, the runner asks R20 again, with the same operation ID and the entry of the fork.
   - The entry holds the fork's name, `github_id` and `private`, and in `fork` the `parent_github_id`, the `owner_github_id` and the `account_id` of the account that writes.
     All of them are in GitHub's answers the routing reads today (`GET /user`, the repository and its `parent` and `owner`).
   - The routing starts only after the parent was allowed.
     It reads the parent's list of forks and the metadata of the account's repository of the same name; what is no fork of the parent is dropped and reported nowhere.
   - The hub decides by the statement for a fork in section 3.2.
2. **In the registration** the same entry stands in `repositories`, and the hub decides again in its transaction.
   With an `allowed` fork the hub writes or updates the fork's record in `hub.org_repository` (`state = 'fork'` for a new one), and the audit row names fork and parent.
3. **When the account has no fork yet**, GitHub makes it only after the registration.
   - Ask and registration then hold an entry without name and `github_id`, with `fork.create` true, the parent and the account; the hub runs S1 for the parent with `write`.
   - After GitHub's answer to the creation the runner asks once more, with the full entry, before it syncs a branch or writes anything into the fork.
     The hub decides by the parent's live assignment again, only for a registered operation of this session that has not ended, and writes the record.
   - On `refused` the operation ends with `repository_not_released`; the new fork stays at GitHub without any content of the task.

- A fork that is not allowed is `refused` and never `held`, because an admin's assignment is not what is missing; a missing assignment of the parent already held the operation at the first ask.
- The same holds for the fork a pull request is opened from, for the head of a merge of the base and for another writing account the runner chooses (`pulls.py`, `merge_base.py`, `commit.py`).
- Before RA-05 there are few assignments yet, so the hub writes the record of a reported fork whenever its parent has a record, the account owns it and no stored owner or parent contradicts.
- The hub checks the report against its records and cannot ask GitHub for a private fork of a person; a device that reports wrong IDs is a manipulated one (`threat-model.md`, section 6).
- Before RA-05 the asks are made and recorded like all others and refuse nothing.

**A fork the session names, and its parent.**
`github.rebase` names the task's own fork as `repo`, and `upstream` may be left out: the runner then takes the fork's parent from GitHub's answer (`src/agent_runner/github/rebase.py`).

1. **First ask:** the fork by its name, and `upstream` when it is given.
   - A fork with an assignment of its own is decided by S1 like every repository.
   - For a record with `state = 'fork'` whose parent is assigned to the workgroup the answer is `metadata`: the runner may read the fork's metadata and `GET /user`, and nothing else.
   - Every other name is a repository of its own, which is held or, for a read, public.
2. **Second ask, before any access to the parent:** the entry of the fork with its `fork` object, and the parent as an entry of its own with name, `github_id` and the action `read`.
   - It is made also when `upstream` was given, because only now the parent's ID is known, and also when the fork has an assignment of its own.
   - The fork passes by the statement of section 3.2, or by its own assignment; the parent passes by S1 alone.
   - A fork that does not pass after `metadata` is held or refused as a repository of its own; the session sees no difference.
   - For a parent that is not assigned the answer is `public` (section 4.3): the runner reads it with a credential that opens no private content, and the operation is held when GitHub does not find it.
3. **The registration** binds both entries: ID and `write` for the fork, ID and `read` for the parent.
   The executor takes the parent from the registered entry and reads no other repository.

- The bound holds for a person's account and for a company account's App.
  Today the App reads the parent with the operation's own client where it is not installed there, and the executor reads the parent's history through the fork, because GitHub shares the objects of a fork network.
  From RA-05 on neither way is taken for a parent that is not `allowed` or `public`: no tip, no comparison and no object of it is asked for, also not through the fork.
- GitHub's answer about the fork names the parent; the runner uses it for the second ask alone and passes it to nobody before the decision.
- The same two asks serve every other operation that names a recorded fork, for example a push.

A read answered `public` is registered as a public read, and the registration names no record.

The answer also says whether it decides.
Before RA-05 the answer has `enforced: false`: the hub records the use (section 2.7), and the sealed list decides as today.
From RA-05 on the answer has `enforced: true` for every workgroup whose cutover is `done` (section 2.9): the runner does not read the sealed list any more, so an older, narrower list can never refuse an assigned repository.
For the short time a workgroup's cutover is not `done`, ask and registration treat it as before RA-05: `enforced: false`, no hold, and no refusal by the hub.
The hub reads that state by key, without a lock, so neither waits for the cutover.
An operation registered in that time counts as registered before the cutover.
Wherever this document says "from RA-05 on" about the decision on a task's repositories, it means from `done` of the task's workgroup on; the refusal of a vault item in `web.request` holds from the deployment.
`enforced` follows from the deployed code and that state, which goes one way and which nobody sets; it is not a setting.
The runner keeps per workgroup that it got `enforced: true` once.
From then on `enforced: false`, or a hub without the route, is no decision for that workgroup (point 6), so an older hub opens nothing.

`github.list_repositories` names no repository: from RA-05 on the hub answers it from the assignments, and the device asks GitHub for no list.

The decision comes before every copy: before the hub answers from its mirror, where today a recent proof of GitHub's right is enough (`src/agent_hub/ghmirror/sessionread.py`), and before the runner answers from its memory, which is kept per installation and repository and shared by all workgroups of the device (`src/agent_runner/github/quota.py`, `client.py`).
GitHub's proof stays as the outer bound.

Background reads of the device that are no operations (pull request watch, auto-merge, outcomes, stand-in) ask the same route with a purpose instead of an operation ID; they are never held: a repository that is not released is skipped.

### 4.3 Public content

- A read of a repository that is not assigned is always answered `public`, also when the hub has a private record or none, so the answer says nothing.
- The device then reads with a credential that cannot open private content: an installation token limited to one assigned repository with `metadata: read`, or no credential.
  A person's own account is never used for it, because it could open a private repository.
  `src/agent_runner/github/app.py` notes that GitHub answers every read of a public repository to any token.
  **To verify in RA-05:** that this also holds for the smart HTTP fetch; otherwise the fetch is anonymous, with GitHub's lower limit for anonymous requests.
- When GitHub answers "not found", the device asks again with `public_failed: true`, and the hub holds the operation (section 4.5).
  The way is the same for a private repository of the organization, for a foreign private one and for a name that does not exist.
- A write is never `public`: without an assignment it is held at once.
- `public` is an answer for `github.*` reads only.
  The other types that name a repository (section 4.2) read or write what the platform knows, so without an assignment they are held at once, whatever the name is.
- What the platform itself knows about a public repository (links, records, reviews, to-dos, check starts, views) needs an assignment.

### 4.4 Tokens and identities

| Who mints | Today | From this rebuild on |
|---|---|---|
| runner, organization's App (`src/agent_runner/github/app.py`) | one repository, exact permissions; an installation-wide `metadata` token for the repository list | `repository_ids` with the ID of the decision; the installation-wide token is no longer minted (RA-05) |
| runner, a person's own account released to a workgroup (ADR-628, `credentials/acting.py`) | whatever the account reaches | not narrowed, but sent only for a repository answered `allowed` (RA-05, below) |
| hub provider (`src/agent_hub/dfx_app/provider.py`) | one repository, echo checked | the decision runs in the same transaction as the order (RA-05) |
| hub's own App client (`src/agent_hub/github_access.py`) | one repository; installation-wide `metadata` for the list | unchanged for organization-level readers; for a workgroup's order the decision first (RA-06) |
| hub's reader App (`src/agent_hub/pulls/github_app.py`) | the whole installation, permissions only | narrowed to the repository read (RA-11) |
| CI controller (`src/agent_runner/ci/github.py`) | not narrowed | narrowed to the repository of the job (RA-11) |
| central executor (ADR-538) | executes no session operation yet (`src/agent_runner/central/operations.py`, `PRECHECKS = {}`) | asks `decide` before it mints; there is no other source of tokens (RA-12) |

The platform cannot narrow the token of a person's own account; the ask and the registration bind its use.
A token GitHub limits by a list names exactly the repositories that passed.
The hub's check applies in any case, whatever the token could reach.
A device still holds the App's key, so a manipulated device could mint a token itself.
RA-05 cannot end that by minting at the hub for the device, because no raw token leaves the hub's provider (ADR-1759, `src/agent_hub/dfx_app/provider.py`), and an organization's own App record is sealed for the hub.
The way is the central executor of ADR-538, so the minting on devices ends with RA-12 (`threat-model.md`, section 6).

### 4.5 The held operation

- When a repository is `held`, the hub writes in one transaction the open request of the workgroup (or finds it), the row of `hub.repository_hold` and the audit row.
- The operation is not registered while it waits; it exists on the device, as every hold today (`pipeline.py`, ADR-066).
  The runner reuses its `held_*` columns with the reason `repository_assignment`, and this reason has neither the 900 seconds of `HOLD_S` nor a share in `HOLD_MAX`.
- Every other operation of the session goes on.
- The device asks again after `retry_after_seconds`, 60 at most; an assignment also sends the content-free hint `repository_access` to the device, so the operation usually goes on within a second.
  The hint is only an accelerator: a lost one costs a minute.
- **The assignment ends the hold.**
  The transaction that inserts the assignment ends every open request of that workgroup whose name resolves to the record, old names included, and every hold on them.
  Nothing of it is left to a job, whoever inserts: R4, R18, the job `repositories.resolve` or the cutover.
  The transaction that gives an assigned record a further name does the same for that name.
  A request whose deadline has passed ends as `lapsed` instead, also when the job has not run yet.
  An operation that waits for two repositories goes on when both are assigned.
- **When the session's turn or the session has ended meanwhile**, the hub sends a notice of the new kind `repository` (ADR-1316 P4, `src/agent_hub/notices/`): it wakes the task's main session, names the operation type and says that the repository is released now, or refused.
  A session that is gone is started again as `openpulls.store.start_main` does it today.
  A closed task is not opened: its holds end with `ended`.
- **A task is never ended by a hold.**
  A refusal ends the operation with `repository_not_released` and the text of section 7.4; the session goes on.
- **One deadline.**
  14 days after it was made the request ends as `lapsed` with every hold on it, with the same text; `held_until` in every answer is that time.
  A late operation joins with the time that is left.
  When the time has passed and the job has not run yet, the next ask ends the request itself.
- **A withdrawal** (R16) ends the request as `withdrawn` and all its open holds as `ended` in one transaction, and sets `waiting` to 0.
- **Every end of a request, in short:**
  - `assigned`: its holds end as `assigned`, and the operation goes on once nothing else holds it;
  - `refused`: its holds end as `refused`, and the operation ends with `repository_not_released`;
  - `withdrawn`: its holds end as `ended`, and the operation ends in the same way;
  - `lapsed`: its holds end as `lapsed`, and the operation ends in the same way.
- **An ended hold is final.**
  The runner's next ask with the same operation ID gets the outcome and never opens a new request or a new hold.
  After `assigned` the ask is judged by the live assignment; if that was removed meanwhile, the operation ends with `repository_not_released` and is not held again.
  No later removal, withdrawal or deadline changes the outcome of a request or a hold, and the notice names the stored outcome.
  An operation that waited for two repositories ends as soon as one of them ends otherwise than `assigned`; its other hold ends as `ended` in the same transaction, and the other request goes on without it.
- **Notices.**
  Every end sends the hint `repository_access` to the device; where turn or session has ended, the notice `repository` above says "released" or "not released".
  It names nobody who refused or withdrew, and `told_at` keeps it from being sent twice.
- **A new try** is a new operation.
  After a withdrawal or a lapse it opens a new request with a deadline of its own.
  The exception is a task whose hold ended by a withdrawal in the last 24 hours: it gets the refusal, as after a refused request, so an agent does not repeat it in a loop.
- **Two at the same time.**
  Joining, deciding, withdrawing, lapsing, assigning and removing an assignment take the workgroup's advisory lock for requests first, before every other lock, and then the rows of the requests in the order of their IDs.
  So whichever commits first decides, and the second finds the request ended: a withdrawal after the assignment is `409 decided`, an assignment after the withdrawal is made and changes no ended hold.
  An ask runs S1 again once it holds the lock, so no request is opened beside an assignment.
  An operation that meets a request that has just ended does not join it and is judged anew.
- Restart of the device, restart of the hub and a restored checkpoint change nothing: the hold is a row, and the runner asks again.

### 4.6 A removed assignment while a task runs

- The removal holds for every ask, registration and token from its commit on.
- The hub sends the hint `repository_access` to the devices of the workgroup; the runner drops queued operations and cached tokens of the repository and discards its cached archive for the workgroup.
- An operation that GitHub is already carrying out finishes, and a token already minted lives until it expires, at most one hour.
- What the workspace of the session holds stays there.

## 5. Enforcement in the hub's own work

### 5.1 The rule

A reader that works for the organization (pull reader ADR-1137, webhooks ADR-1937, mirror, lists of test runs ADR-2784) goes on reading what the organization's scope covers (`src/agent_hub/github_access.py`, ADR-1778).
It stores; whoever takes something out passes the decision.
Work for a workgroup, a task or a person passes the decision before it starts and again before its last write to GitHub.

### 5.2 Merge requests, merge grants, auto-merge, release

- A merge request a session makes belongs to its task and is judged for the task's workgroup, with `write`.
- A merge request a person asks the hub to carry out has no task in this sense, whichever link it was opened from, and is judged by the person's own decision for `write` (section 3.2).
  The person needs `access = 'write'` in a workgroup, not archived, that holds the assignment; reading there is not enough.
  An admin's own merge needs no assignment (E-102).
  The grant or the role the request needs today stays a second condition.
- A session's `github.merge` (ADR-1905) is judged for its task's workgroup, and its task owner needs the write right in that workgroup, as today.
  Its refusal `switch_off` now follows `auto_merge` of the repository's rule instead of the switch of the workgroup, and `opt_out` follows the setting of the pull request.
- A merge grant and a merge order name person, repository and base; the workgroup column stays as the place of origin and no longer decides.
  They have effect only while the person may write to the repository by the same decision.
  Every open one is kept: the same person, repository and base in two workgroups become one with the later end, and the proposal names each whose effect gets wider.
  Who may set a grant stays as it is: an admin or a merge manager (`src/agent_hub/merging/managers.py`, ADR-1660, amendment of 2026-12-29).
- Auto-merge of one pull request has one setting and one state per pull request (`hub.repository_pull_merge`); the setting per task (ADR-695) stays with the task.
- Auto-merge takes a pull request only while at least one of its links belongs to a workgroup the repository is assigned to; a link of another workgroup neither starts nor holds it.
- The responsible task of a pull request is chosen among the tasks of workgroups the repository is assigned to; when that assignment ends, the next linked task becomes responsible, or none.
- Auto-merge reads `auto_merge`, its merge account and the merge criteria from `hub.org_repository_rule`.
- The merge executor (ADR-1660) decides once more in the transaction that takes the merge request, and again right before its write to GitHub, because the assignment may have been removed since.
- Release requests, approvals and exceptions are shown by the reach of their repository; the passkeys and the people who may approve stay as they are.

**A person's own act on GitHub** (ADR-3726, `src/agent_hub/personacts/`) is written with the person's own account, and GitHub judges its right at the write.

- It needs only that the person reaches the repository: `read` of section 3.2, and an admin always.
  The rule for `write` above does not hold for it, nor for a `hub.merge_request` with `person_act` set, which the merge executor never claims.
- **The order** (`POST /v1/orgs/{org}/person-acts`).
  The decision comes right after the checks that name no repository: the membership, the form of the body, and that no session asks.
  It comes before `release_approval_required`, the GitHub right, the conditions of the pull request, and the lookup of a run or a workflow.
  - A hidden repository and one the hub does not know are both answered `404 not_found`; today an unknown one gives `409` with `pull_unknown` for an act on a pull request.
  - `pull_unknown` stays for an unknown number in a repository the person reaches.
- **The question before the write** (`POST /v1/device/requests/{id}/person-act`).
  The hub decides again once it knows that the act was neither replaced nor written, before it judges anything else, and in the transaction that sets `written_at`.
  - Without the reach the answer is `ended` with the existing reason `right_missing`; `written_at` stays NULL, nothing is written, and no text names the repository.
    The executor reports it as `act_no_access`, as today.
  - An assignment removed between the order and the write therefore stops the write.
- **GitHub's right** (`hub.github_right`) decides only which acts the page offers and never gives reach.
- **A release** goes on through `POST /v1/workgroups/{wg}/release-approvals` with its own conditions: `wg:write`, the deploy target and the passkey.
  Its merge by the person's own account passes the same question before the write.

### 5.3 Check starts and workflow dispatch

`hub.ci_start` and the coordinator's own starts check the repository for the workgroup that asked; a start the hub makes for a pull request without a workgroup needs at least one assignment of the repository.
A start belongs to the repository and keeps the workgroup that asked; a controller takes the starts of the repositories it serves, on a device that serves the asking workgroup or the whole organization.
The fixed place of a repository in the controller of checks (`src/agent_runner/ci/repos.py`) comes from `fixed_task_id`; until the hub delivers it the operator's file holds, and a difference is reported.

### 5.4 Links of pull requests

`POST /v1/workgroups/{wg}/pr-links/pulls` and `POST /v1/device/pr-involvement` with a clear `pull` check the decision with `read`.
An existing link whose repository is no longer released stays, is not refreshed, and is shown to the workgroup as "not released".

### 5.5 Attachments and context objects

- An attachment, a whiteboard entry or a checkpoint is sealed with the workgroup key and never leaves the workgroup; it needs no decision when it is read there.
- An object the hub or a device builds from a repository for a task (outcome, stand-in, context of a review) is built only after the decision for that task's workgroup.
- Copying or moving an object to another workgroup is not offered today and is not added.
- A restored checkpoint fetches its repositories with `github.checkout` (`src/agent_runner/contexts/gitpart.py`) and passes the decision again.

### 5.6 Repository watch and notices

- The watches of `hub.repo_watch` end (section 2.16).
  The watch of a linked pull request (`hub.pr_link_watch`) follows section 5.4.
- A notice the hub writes into a session (`src/agent_hub/notices/`) goes only to a task whose workgroup has the assignment, also a note one task leaves for another.

### 5.7 Further organizations

Records, assignments, requests and the reach are per organization, and every statement binds `org_id`.
A webhook delivery is applied to the organization its installation is bound to.
The provider goes on serving one organization (ADR-1759).
A private organization has its own records (ADR-1907); nothing here reads across organizations.

**The mapping of a GitHub owner** (`hub.gh_owner_map`, `src/agent_hub/ghmirror/owners.py`) is the one place where an organization meets another one today.
`PUT /v1/orgs/{org}/github-owners/{owner}` answers `409 conflict` when another organization has an open request or mapping of the owner, and so tells an admin that the owner is known elsewhere.
A refusal with another text would still tell it, because an owner nobody holds is accepted.
So from RA-07 on:

1. The request is accepted, stored and answered the same way whether or not another organization has the owner: `confirmed: false`, with the ID of the own request.
2. The partial unique index `gh_owner_map_open` on `(owner)` is replaced by two: `(org_id, owner) WHERE ended_at IS NULL` for the requests, and `(owner) WHERE confirmed_at IS NOT NULL AND ended_at IS NULL` for the mapping, so an owner still has at most one confirmed organization.
3. The confirmation reads the request by its ID.
   Only the platform operator, who confirms, gets `409 conflict` while another organization has the confirmed mapping, and ends that one first when it is wrong.
4. An organization sees only its own request, which stays "not confirmed" until the operator confirms it or somebody ends it; no text names a reason.
5. The right to ask stays with an admin of the organization, and neither `PUT` nor `DELETE` looks at the reach: a new owner has no record yet.
6. A mapping releases nothing; which repositories a workgroup reaches is decided by the assignments alone.

## 6. Filtering of every read route and every way out

### 6.1 The generic rule

1. A route shows a repository, and everything that names it, only when the caller's subject reaches it.
2. The filter is part of the statement that reads the rows, never a pass over the answer, so pages, cursors and limits count visible rows only.
3. A count, sum, chart or "newest change" time is read as it is stored for the reader's reach set (section 2.17) and never computed, added up or corrected while a request is answered (E-101).
   While no figure of exactly this reach is stored, the answer withholds it with the state `updating`.
   A stored figure for the whole organization is served to organization admins only.
   A cursor and an ETag, which no page shows, come from the visible rows only.
4. A path that names a repository that is not visible answers `404 not_found`, the same as an unknown name, and the check runs before any other.
5. A write to a not visible repository also answers `404 not_found`, not `403`, because `403` would confirm it.
6. A live frame says only "something changed" and names no repository; it goes only to people who reach the repository.
7. A row that names several repositories is shown with the names the caller reaches and without a hint that others exist.
8. A row whose repository cannot be resolved is shown to organization admins only.
9. The rule holds for a session with the reach of its workgroup.

### 6.2 What it applies to

The binding list, route by route with its filter and its package, is Part 3 of `inventory.md`, together with the other exits it lists.
Its filters are built like this:

| Filter of the inventory | Subject | How the statement does it |
|---|---|---|
| Row | the person, or the session's workgroup | join with `reach` of S2 on `repository_id`; a single object outside it is `404` |
| Count | the same | the stored figure of the reader's reach set (section 2.17), withheld while the reach is stale |
| Task | the workgroup of the task | the row stays; its pull request facts are joined with the workgroup's reach, and absent without it |
| Device | the session's workgroup; without a session the workgroups of the device | S1, or `reach` of these workgroups |
| Platform | operators | right as today; the repository name only for an admin of its organization |

Absent facts are left out without a word such as "hidden".

The groups in short; the numbers in brackets are the notes below the table:

| Group | Today | After RA-07, or the package named |
|---|---|---|
| the lists of pull requests, `/v1/orgs/{org}/pulls` and below (1) | `org:member` | lists over the reach, and its stored figures |
| `/v1/orgs/{org}/pulls/{owner}/{name}/{number}` with `/records`, `/todos`, `/notes`, `/auto-fix` | `org:member` | `404` without reach |
| `GET /v1/orgs/{org}/person-acts` (10) | `org:member` | `404` without reach, before the right at GitHub is read |
| `/v1/orgs/{org}/github/{owner}`, `/entries` | `org:member` | everything over the reach; an owner without a visible repository is `404` (2) |
| `PUT` and `DELETE /v1/orgs/{org}/github-owners/{owner}` | `org:admin`; the end also an operator | no filter, also for a new owner; no word of another organization (3) |
| other lists and settings of the organization that name repositories (4) | organization or workgroup right | entries over the reach; an admin's list with hidden entries is shortened for a member |
| `/v1/workgroups/{wg}/…` with a repository in the path or the answer | workgroup right | the workgroup's assignments |
| reads of a device for an operation (5) | device right | RA-05: the workgroup of the operation |
| the other reads of a device (6) | device right | RA-06: the session's workgroup; without a session the workgroups of the device |
| `/v1/device/github-events` | platform devices, sealed | the same devices, with the filter Device |
| `/v1/tasks/{task}/glance` and other task views | `task:read` | the task's workgroup; links to repositories not released any more keep number and state "not released" |
| writes of a workgroup that answer with a link or its auto-merge (7) | `wg:write`, for the auto-merge also `org:admin` | RA-06: filter Task, so facts about the pull request only while its repository is assigned |
| `PUT /v1/workgroups/{wg}/merge-constraints` | `wg:write` | no filter; decides nothing from RA-05 on, removed by RA-10 |
| writes of a to-do, `POST /v1/tasks/{task}/todos` and below it `/done`, `/drop`, `/reopen` | `task:write` | the task's workgroup; without the assignment `404` as for an unknown pull request |
| task lists, boards, backlog, session starts, attention, milestones, main agents and their counts (8) | as today | filter Task and Count; a milestone's state and figures are those of the reach (section 2.17) |
| audit: `/v1/orgs/{org}/audit`, `/v1/me/audit`, `/device/workgroups/{wg}/audit` | as today | a row that names a repository out of reach is left out; an old row without `repository_id` as in section 2.14 |
| notifications, mail, web push, Telegram bridge | recipient's kind | the decision at the time of sending, for each recipient; the text is built after it |
| the suggestions for a task's repository (ADR-107) | the connected accounts and the list | the assignments of the task's workgroup; free input stays |
| search, reports, exports, support views | as today | the same filter in their statement |
| `/v1/platform/…` about GitHub and images, reads and writes (9) | platform operators, or the platform root | right as today; without repository names for a non-admin of the organization |

1. `/v1/orgs/{org}/pulls`, and below it `/summary`, `/changes`, `/open-counts`, `/open-list`, `/open-all`, `/open-history` and `/auto-fix`.
2. Repositories, tests and endpoints are filtered over the reach, and the counts are its stored figures.
   An admin sees every record, and `missing.repos` goes to admins only.
3. An owner without a repository is no `404` here, so an admin can map a new owner; section 5.7 says what the answer holds.
4. Below `/v1/orgs/{org}`: `/pull-overview`, `/pulls/ignores`, `/measuring-runs`, `/merge-rules`, `/pr-intents`, `/workflow-runs`, `/repairs/…`, `/records/{record}/findings` and `/release-reviews`.
   `/v1/me/release-reviews` takes the same filter in each organization.
   `/deploy-attention` follows with RA-09, by the releases of its targets, because a deploy target has no repository before.
   The routes `/merge-freeze` and `/merge-managers` need no filter: they hold for the whole organization and name no repository (`contracts/api/org-merge-freeze.response.json`, `org-merge-managers.response.json`).
5. `/v1/device/github-mirror/…`, which always names an operation, and `/v1/device/core-pulls/…` with `operation`.
6. Below `/v1/device`: `/core-repos`, `/core-pulls/…` without `operation`, `/core-reviews/…`, `/core-local-ci/…`, `/core-writer/…`, `/pr-watch`, `/pr-links/…`, `/ci-starts`, `/fix-orders`, `/notices`, `/state`, `/tasks/…` and `/workgroups/{wg}/…`.
7. `POST /v1/workgroups/{wg}/pr-links` and `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`.
   The second also needs the decision for `write` before it changes the setting of the pull request (section 5.2); switching auto-merge off stays allowed without the assignment, because it opens nothing.
8. Among them `GET /v1/orgs/{org}/boards/{board}/backlog`, `/backlog/tasks` below it, and `GET /v1/orgs/{org}/session-starts`.
   Their rows hold a number of pull requests and reasons, which follow the reach of the task's workgroup.
   The query of tasks filters by `overview` and `situation` (`src/agent_hub/tasks/query_fields.py`), whose value can say that a pull request waits for its merge, and some routes take both and `work_state` as parameters of their own.
   So every place that evaluates the query, a fixed filter or a count reads the attention of section 2.14, which rests on assigned repositories alone: task lists and their counters, `/v1/orgs/{org}/attention`, boards, backlog, saved filters, dates and automation rules.
9. The reads of hooks, quota, capacity, mirror, build rules and images, and three writes: `POST /v1/platform/github-owners/{owner}/confirm`, `POST /v1/platform/github-hooks` and `POST /v1/platform/image-builds`.
   The writes name an owner or a commit of the platform's own images and need no filter; RA-07 changes only when the confirmation answers `409` (section 5.7).
10. The page shows the pull request, its open conditions, the person's right at GitHub and earlier acts.
    An agent paired to a session may read it and gets the reach of the session's workgroup (section 1, rule 5); ordering an act stays closed to every agent (`src/agent_hub/agents/scope.py`).
    The audit rows of the acts follow the filter of the audit.
    - `pr.person_act` gets the `repository_id` of its act.
      Its detail names number and head but no repository, so an old row counts as one that names a repository: only admins and its actor see it.
    - `read.org.person_acts` has an empty detail; from RA-07 on the row gets the `repository_id` of the repository that was read.

Three exits need more than a filter:

- **The hub's process log** names the record's ID instead of repository and number, because its readers are not checked against the reach.
- **Audit rows about all coordinated repositories** (`pr.parity`) are booked to the organization, no longer to the default workgroup, whose members all read them.
- **The export of one organization** holds the audit rows of all organizations today, because the audit is one chain (`src/agent_hub/backup/tables.py`); section 6.3 says what it holds instead.

A new route that returns a repository must name its filter: a test walks the route table and fails for a route whose answer schema holds a repository field and which is not entered in `src/agent_hub/repoaccess/filtered.py`, with the filter or with the reason it needs none.

### 6.3 The audit chain stays provable

The hash of an audit row covers its `seq`, all its fields and the hash of the row before it (`src/agent_hub/audit/chain.py`), so a chain with rows taken out cannot be recomputed from the rest alone.

**Answers of the hub.**
Filtering changes no row: it leaves rows out of an answer.
The rows of the audit routes carry no hash (`contracts/api/org-audit.response.json`), so an answer never claims to be a whole chain, and `GET /v1/orgs/{org}/audit/verify` goes on answering from the hub's verification of the complete chain.
Gaps in `seq` tell a reader nothing new, because the chain holds the rows of all organizations.

**The export of one organization** (`agent-hub export --org`, RA-07) gets a new format version:

1. The tables of the whole hub (`HUB_WIDE` in `src/agent_hub/backup/tables.py`, the audit first of all) are not in the file any more, as the organization files of a split backup leave them out today.
2. The organization's own audit rows (`org_id` is the organization) are in it completely.
3. Every other audit row is one line with `seq` and `hash` only.
   A row without an organization is such a line too.
4. The audit anchor and the signed checkpoints are in it; they hold numbers, hashes and signatures.
5. The header names the head of the chain, and the hub's signature in the trailer covers every byte, as today.

| Claim | How a reader of the file proves it |
|---|---|
| no own row was changed | its hash is recomputed from its fields and the hash of the line before it, whichever kind that line is |
| no line was added, removed or moved | `seq` has no gap from the anchor or from 1 up to the head of the header |
| the hash of a foreign row is the one the hub had | an own row right after it only fits that hash; every line named by a signed checkpoint, and the head, must equal it |
| the content of a foreign row | not provable from this file, and meant so: it needs the file of the whole hub |

A foreign line between two checkpoints without an own row after it is covered by the hub's signature of the file alone.
The hub could also declare an own row foreign; the file of the whole hub, which operators keep, shows that.

**Restore.**
A file of one organization is restored only together with the hub-wide file of the same snapshot, by the rule split backups have today; alone it is refused with a text that names the missing file.
The hub-wide file and the complete backup keep every row and are for operators only.

**Tests:** a changed own row, a changed foreign hash before an own row and at a checkpoint, a missing and a swapped line are each found; the file holds no `target_id` and no detail of a foreign row, and no row of `hub.row_history` that names a repository of another organization; the split backup restores to the same head.

## 7. Discovery, requests and admin views

### 7.1 Discovery of repositories

1. **Webhook events.**
   `installation`, `installation_repositories` and `repository` are accepted and stored today in `hub.github_delivery_raw`; the first two are read by nobody (`src/agent_hub/webhooks/deliveries.py`), and the third fills `hub.gh_repo` (`src/agent_hub/ghmirror/facts.py`).
   The job `repositories.discover` (every 5 seconds and on the signal of the relay) reads the deliveries after `delivery_seq` and applies them.
2. **Safety net.**
   The job `repositories.sync` reads the complete list of every installation bound to the organization every 300 seconds, as `InstalledRepositories` does today, and additionally keeps GitHub's `id`, `private`, `archived` and the ID of the `owner`, which the answer holds and today's reader drops.
   The list says that a repository is a fork, but not of which one, so `parent_github_id` comes from the reports of section 4.2 alone.
   It also covers the further installations of ADR-2842, whose deliveries are stored for nobody until the webhook's binding knows them.
   Only a complete list marks a repository as unreachable, and only a record with `source = 'installation'`; a failed or partial read changes no record.
   A record of another source becomes `installation` when the connection reaches it.
3. **What each fact does.**

| Fact | Effect |
|---|---|
| new repository ID | record, open name, no assignment, notification `repository.new` to the admins |
| rename | `full_name`, the old name closed, the new one opened; assignments and rules stay |
| transfer to another owner within the connection | the same as a rename |
| transfer out of the connection, or removed from the installation | `unreachable_at`; assignments stay and decide nothing, because no token is minted |
| back in the connection | `unreachable_at` cleared, the assignments hold again |
| deleted | `gone_at`; the record stops resolving; a new repository of the same name has a new ID and no assignment |
| public to private | `private`; from then on nothing is public any more |
| private to public | `private`; reads of the public content pass, the platform's knowledge stays filtered |

`hub.installation_reach` stays the source of `github_access.Scope` until RA-10 replaces its names by the records.

**What an admin sees:** a repository without an assignment that is not put aside is "new", with name, visibility, owner and the time it was first seen.
The admin assigns it to one or more workgroups or puts it aside; a request for it brings it back to the list.

### 7.2 Admin views

- **Per repository:** its workgroups with who assigned it and when, and every person who reaches it with each workgroup they reach it through; organization admins are named as one group "admins of the organization".
- **Per workgroup:** its repositories and its people.
- **Before an admission:** the repositories the person gains, for the workgroups and the role chosen in the form, minus what the person already reaches.
  R8 selects them from the stored assignments of the chosen workgroups and leaves out what is in the person's stored reach, or for a stale row in the reach of S2.
  That is selecting stored rows and no computing (E-101 point 2): nothing is started, nothing is waited for, and no number is shown.
  The page shows the repositories under each chosen workgroup, one page at a time, and says whether there are more; the confirming button is active once the first page is there.
  It covers the direct admission, the invitation into the organization, a new access to a workgroup and the role admin ("every repository of the organization").
  The default workgroup is always part of it, also for an invitation that names no workgroup, because every member has write access there.
  An invitation shows the gain when it is made.
  When the person accepts, the notification to the inviting admin links to the same view for the workgroups of the invitation, read anew and without the person, whose reach already holds them by then.
- **Assigning to the default workgroup** says in plain words that every member of the organization reaches the repository from then on.

### 7.3 Access requests

- **Who asks:** any person with access of their own to the workgroup, reading or writing, for that workgroup only; and a task, through the hold.
  An organization admin needs no request and assigns directly.
- **What it names:** a repository name, whether the work writes, and an optional reason, sealed with the workgroup key.
- **Duplicates:** an open request for the same workgroup and name is answered with the open one, and a further hold joins it and its deadline (section 4.5).
  After a refusal the same name may be asked again; a task that asks again within 24 hours of a refusal or a withdrawal gets the refusal, so an agent cannot repeat it in a loop.
- **Bound:** at most 50 open requests per workgroup.
- **Who decides:** an organization admin acting in person, never a session, also not one of an admin's task.
  The admin sees the stored `match`: the name is a record, resembles one (a typing error), or is unknown to the connection; the requester never does.
- **A name without a record** (a foreign public repository, or one only a person's own account reaches) can be released too, so an admin is never stuck.
  The hub keeps the release in `approved_at`, and the request stays open until the hub knows the repository's ID.
  - **The hub reads, never a device.**
    The background job `repositories.resolve` reads the metadata of every released name without a record every 60 seconds, and of every record with `source = 'public'` every 300 seconds, with the hub's own client of the App.
    It runs on its own cadence and is part of the central synchronization (E-93): no operation and no request starts a read or waits for one, and `read_at` and `read_outcome` keep its result.
    It sees public repositories and those of the connection.
  - **What the hub cannot see**, a private repository only a person's own account reaches, ends as `not_found`.
    The admin then sees "The platform cannot see this repository; enter its ID from GitHub" and enters it (R18, `github_id`), so an admin is never stuck.
    The record gets `source = 'account'` and counts as private.
    Until RA-12 the central side has no credential for such a repository, because only devices open a person's GitHub record, and no device reads for this decision.
  - **From RA-12 on** the central executor of ADR-538 reads the ID, on the cadence of the job and never triggered by an operation (E-93 point 3), and nobody has to enter it.
    - Its credential is the GitHub identity of the person in `requested_by`: for a task its owner, as ADR-628 asks, for a request in person that person.
    - The identity must be released to the workgroup of the request, and the person must still have access there; otherwise the name stays `not_found`, and the admin enters the ID.
    - It is never the account of the deciding admin or of anybody else, and it reads only the metadata of the one released name.
    - The token stays in the central executor; the hub gets the ID, the name and the visibility.
  - **A wrong ID opens nothing.**
    The device compares the ID GitHub answers with the record's before it uses anything (section 4.2), and a difference ends the operation and is shown to the admins.
  - With the ID the hub makes the record, the assignment and the end of the request in one transaction, in the name of the admin who released it, and the held operation goes on.
  - An ID that already belongs to a record of the organization under another name makes no assignment: the admin sees that record and assigns it, or refuses.
- **Audit:** `repository.request`, `repository.decide`, `repository.assign`, `repository.remove`, `repository.aside`, `repository.rules`, `repository.cutover_exclude`, `repository.cutover_confirm`, `repository.hold`, `repository.hold_end`, `repository.resolve` (R28, section 2.14).
  The detail holds IDs; the asked name stands only in the row of the workgroup that asked.
- **Notifications:** `repository.requested` to the admins, `repository.decided` to the requester, `repository.new` to the admins; from RA-05 on `repository.cutover_stuck` to the admins (section 10.3).
  `ref` holds IDs only; the name is read when the notification is opened.

### 7.4 The texts

Each text is shown as one paragraph.

Held:

> This operation waits: `<name as typed>` is not released to this workgroup.
> The admins of the organization have been asked; the operation goes on by itself once they release it.

Refused and lapsed:

> `<name as typed>` is not released to this workgroup.
> The admins of the organization decide which repositories a workgroup reaches.

The name is the caller's own text, never the record's current name.
Both texts are the same for an existing, an unknown and a deleted repository.
An organization admin reading the task sees the button "Release to this workgroup" beside it.

## 8. Routes and statements

### 8.1 New routes

All answers are JSON; lists take `limit` (1 to 100, default 50) and `after`, and answer `next`.
"Admin in person" means `org:admin`, asked by the admin or by their agent with full access; an agent that acts as a session gets `403 mode_needs_instruction` (section 1, rule 5).
Every write is audited in its transaction.

| No. | Method and path | Right | Request | Answer | Errors | Package |
|---|---|---|---|---|---|---|
| R1 | `GET /v1/orgs/{org}/repositories` | `org:member`, filtered; an admin sees all | `state=new,assigned,aside,unreachable,fork` (admin), `q` | `items[{id, name, private, archived, state, first_seen_at, workgroups}]`; for a member only the workgroups they read | `404` | RA-01, assignments RA-02 |
| R2 | `GET /v1/orgs/{org}/repositories/{id}` | reach | | record, its workgroups; for a member only those they read | `404` | RA-02 |
| R3 | `GET /v1/orgs/{org}/repositories/{id}/people` | `org:admin` | list | `items[{user_id, via:[wg_id]}]`, `admins` | `404` | RA-02 |
| R4 | `PUT /v1/orgs/{org}/repositories/{id}/workgroups/{wg}` | admin in person | `{request_id?}` | the assignment; `200` also when it exists | `404`, `409 archived`, `409 gone` | RA-02 |
| R5 | `DELETE /v1/orgs/{org}/repositories/{id}/workgroups/{wg}` | admin in person | | `{removed_at}`; also an exclusion for the cutover (section 2.9) | `404` | RA-02 |
| R6 | `PUT /v1/orgs/{org}/repositories/{id}/aside` | admin in person | `{aside}` | the record | `404`, `409 assigned` | RA-01 |
| R7 | `GET /v1/workgroups/{wg}/repositories` | `wg:read` | list | `items[{id, name, private, assigned_at}]` | `404` | RA-02 |
| R8 | `GET /v1/orgs/{org}/admission-gain` | `org:admin` | `role`, `wg` (1 to 50), `person?`, list | what the person gains (below) | `400`, `404` | RA-02 |
| R9 | `PUT /v1/workgroups/{wg}/repository-list` | `wg:write` or `org:admin`, never a session | the newest event and its values, or an entry by hand (below) | the row | `409 settings_stale`, `409 constraints_mismatch` | RA-03 |
| R10 | `GET /v1/orgs/{org}/repository-cutover` | `org:admin` | `wg?`, list | per workgroup the row of `hub.repository_cutover_count` and its confirmation; entries; differences of rules | `404` | RA-03 |
| R11 | `PUT /v1/orgs/{org}/repository-cutover/{id}` | admin in person | `{excluded}` | the entry | `404`, `409 applied` | RA-03 |
| R26 | `POST /v1/orgs/{org}/repository-cutover/confirmations` | admin in person | the versions to confirm (below) | the confirmations | `404`; per item `stale`, `unknown`, `disputed`, `applied` | RA-03 |
| R12 | `GET /v1/orgs/{org}/repositories/{id}/rules` | reach | | rules, `effective`, `differences` (admin) | `404` | RA-04 |
| R13 | `PUT /v1/orgs/{org}/repositories/{id}/rules` | admin in person | every rule, `set_at` of the row read | the row | `400`, `404`, `409 stale` | RA-04 |
| R14 | `POST /v1/workgroups/{wg}/repository-requests` | own access to the workgroup; a session for its workgroup | `{name, writes, reason_sealed?}` | the request, `201` or `200` for the open one | `400`, `404`, `409 already_released`, `429 too_many_requests` | RA-08 |
| R15 | `GET /v1/workgroups/{wg}/repository-requests` | `wg:read` | `state`, list | requests without the record | `404` | RA-08 |
| R16 | `POST /v1/workgroups/{wg}/repository-requests/{id}/withdraw` | requester or `wg:write` | | the request; its open holds end with it (section 4.5) | `404`, `409 decided` | RA-08 |
| R17 | `GET /v1/orgs/{org}/repository-requests` | `org:admin` | `state`, list | requests with the stored `match`, `match_id`, `read_outcome` and `waiting` | `404` | RA-08 |
| R18 | `POST /v1/orgs/{org}/repository-requests/{id}/decision` | admin in person | `{decision: assign or refuse, repository_id?, github_id?}` | the request; without a record it is released and stays open until the ID is known | `404`, `409 decided` | RA-08 |
| R19 | `GET /v1/tasks/{task}/repository-holds` | `task:read` | | open holds with name, type, since, request | `404` | RA-05 |
| R20 | `POST /v1/device/repository-access` | `device:wg` of the session's workgroup | the operation and at most 10 repositories (below) | `enforced` and a decision per repository (below) | `400`, `404` | RA-02, enforced RA-05 |
| R21 | `GET /v1/orgs/{org}/deploy-targets` | `org:admin` | list | targets with repository and releases | `404` | RA-09 |
| R22 | `PUT /v1/deploy-targets/{id}/workgroups/{wg}` | admin in person | `{epoch, sealed}` | the release; replaces a copy with an older epoch (section 2.13), and the same epoch again changes nothing | `404`, `409 not_assigned`, `409 epoch` | RA-09 |
| R23 | `DELETE /v1/deploy-targets/{id}/workgroups/{wg}` | admin in person | | `{removed_at}` | `404` | RA-09 |
| R25 | `PUT /v1/deploy-targets/{id}/repository` | admin in person | `{repository_id}` | the target | `404`, `409 named` | RA-09 |
| R27 | `GET /v1/orgs/{org}/ambiguous-repositories` | `org:admin` | `kind=merge_grant,merge_order,merge_rule,link,record,task_link`, list | ambiguous rows not settled yet, with the records that bore the name | `404` | RA-05 |
| R28 | `POST /v1/orgs/{org}/ambiguous-repositories` | admin in person | the rows to settle (below) | the rows | `404`; per item `resolved`, `not_a_candidate` | RA-05 |

The bodies too long for the table:

- R9, request: `{scope_seq, event_id, repositories, pr_draft_default, unsigned_commits, fixed_tasks}`; from an admin also `{scope_seq, event_id, repositories, by_hand: true}`.
- R8, answer: `{everything, items:[{wg, id, name, private}], next}`, in the order of `wg` and `id`; a repository of two chosen workgroups stands under both.
  With `role=admin` it is `everything: true` without items, and for a person who is an admin already `everything: false` without items.
  The hub adds the default workgroup by itself when the person is not a member yet.
- R20, request: `{operation_id or purpose, session_id, type, repositories:[{name?, action, github_id?, private?, public_failed?, fork?}]}`.
  `fork` is `{parent_github_id, account_id, owner_github_id?, create?}`; `name`, `github_id` and `owner_github_id` are missing exactly with `create: true`, and S1 then decides for the parent (section 4.2).
  The registration takes the same entries.
- R20, answer: `{enforced, repositories:[{name, decision, github_id?, current_name?, rules?, held_until?, retry_after_seconds?, text?}]}`.
  `decision` is `allowed`, `public`, `metadata`, `held` or `refused`; the registration never accepts `metadata`.
- R26, request: `{items:[{wg, digest}]}`, 1 to 50; each is confirmed or refused for itself.
- R28, request: `{items:[{kind, key, repository_id or none: true}]}`, 1 to 50; each is settled or refused for itself.
  `none: true` is the answer "none of these" (section 2.14); `resolved` refuses only a row whose repository is known already.

R24 is not used.
Every answer with a figure of section 2.17 also has `figures_state`, `ready` or `updating`.

`409 already_released` in R14 tells a member only what R7 shows them anyway.
R9 takes the values from any person with the right who names exactly the newest event, not only from its author as `merge-constraints` does; otherwise a workgroup whose author left could never publish.
An admin can publish because an admin can read every workgroup; a publication of an admin settles a dispute, and an entry by hand serves an event nobody can open any more.

### 8.2 Changed routes

| Route | Change | Package |
|---|---|---|
| `POST /v1/device/operations` | clear field `repositories`; recorded from RA-02, required and binding from RA-05 (below) | RA-02, RA-05 |
| `PUT /v1/workgroups/{wg}/merge-constraints` | stays until RA-10, decides nothing from RA-05 on | RA-05, RA-10 |
| `PUT /v1/workgroups/{wg}/auto-merge` | `409 moved`, naming the rules of the repository, once the cutover made them effective (below) | RA-04 |
| `/v1/workgroups/{wg}/merge-grants`, `/merge-orders`, `/merge-requests`, `/pr-links/…` | the decision; grants and orders by repository | RA-06 |
| `POST /v1/orgs/{org}/person-acts`, `POST /v1/device/requests/{id}/person-act` | the decision for `read` (section 5.2) | RA-06 |
| every route of section 6.2 | the filter | RA-07; reads of a device RA-05 and RA-06 as named there |
| `PUT /v1/orgs/{org}/github-owners/{owner}`, `POST /v1/platform/github-owners/{owner}/confirm` | only the confirmation answers `409` for another organization's owner (section 5.7) | RA-07 |
| `/v1/workgroups/{wg}/deploy-targets`, `/v1/deploy-targets/{id}/…`, `/v1/orgs/{org}/deploy-attention` | access by release instead of the owning workgroup | RA-09 |

From RA-05 on `POST /v1/device/operations` refuses with `repository_not_released`, and without the field with `runner_outdated`, for every type that names a repository (section 4.2).

`PUT /v1/workgroups/{wg}/auto-merge` answers `409 moved` when the workgroup has an assignment and each of its repositories has an effective rule row.
That reads stored rows and no stage of the rollout, so it holds after a revert of RA-05 too (section 10.5).

Every route and body gets its entry in `contracts/` (changed in the source the copy comes from, `contracts/README.md`), `docs/platform/spec/03-api.md`, `docs/platform/hub-call-inventory/routes/`, `docs/platform/agent-parity.md` and `docs/platform/measurements/response-times.csv`.

### 8.3 Statements and their indexes

| Statement | Routes | Reads | Index |
|---|---|---|---|
| S1 decision | R20, registration, executors | 1 row per table; for a person their workgroups | names, keys, unique assignment, `wg_access_user` |
| S2 reach of a person | every filtered list | 1 row, or the person's workgroups | `wg_access_user`, unique assignment |
| S3 list of records | R1 | one page | `(org_id, first_seen_at DESC, id DESC)`; `q` is a prefix on the open name index |
| S4 workgroups of a page of records | R1, R2 | at most 100 records | `(repository_id) WHERE removed_at IS NULL` |
| S5 people of a record | R3 | workgroups of the record, their accesses, one page | the same, `wg_access` key |
| S6 repositories of a workgroup | R7 | one page | unique assignment |
| S7 proposal of the organization | R10 | one page of entries, and at most 200 stored rows of counts | `(org_id, wg_id, name)`, `(org_id, wg_id)` |
| S8 open requests | R14 to R18 | one page | the three indexes of section 2.11 |
| S9 end of requests with their holds | R4, R16, R18 | at most 50 open requests and 500 open holds of the workgroup | `(request_id) WHERE ended_at IS NULL` |
| S10 due requests with their holds | job every minute, one request per transaction | | `(expires_at) WHERE state = 'open'` |
| S11 stored figures of a reader | every route that shows a figure | the reach row, and one row per number | keys of section 2.17 |
| S12 chart | `/pulls/open-history` | the reach row, and at most 31 rows of one line | unique key of `core_pull_open_day` |
| S13 gain of an admission | R8 | the assignments of at most 50 workgroups, one page, and the reach row | unique assignment, keys of records and reach |
| S14 decision about a fork | R20, registration | 1 row per table | `(org_id, github_id)`, unique assignment |
| S15 state of the cutover | R11, R20, R26, registration | 1 row | key of `hub.repository_cutover_state` |
| S16 ambiguous rows | R27 | one page of one kind | per table `(org_id) WHERE repository_id IS NULL`; key of `hub.ambiguous_repository_none` |
| S17 incomplete rules | the hub's merges; job | 1 row, and the constraints of the contributing workgroups | keys; unique assignment by repository |

- No route calls GitHub, waits for a device or builds a derived row (E-101).
- No statement of a route counts, adds up or groups: a test reads the statements of the routes of section 6.2 and fails on an aggregate function that is not entered with its reason.
- R4, R16 and R18 end every request concerned with all its holds in their own transaction; the bounds of the workgroup, 50 open requests and 500 open holds, keep it within its maximum.
  RA-08 and RA-05 measure it at both bounds.
- The figures are measured at the hub per single request (ADR-1191) before each package leaves its pull request.

## 9. Command line and web

### 9.1 Command line

New commands belong to `agent-platform`, which holds the workgroup and GitHub commands today.

| Command | Does | Package |
|---|---|---|
| `agent-platform repos org [--state new]` | R1 | RA-01 |
| `agent-platform repos show <name>` | R2, R3, R12 | RA-02 |
| `agent-platform repos assign <name> --wg <wg>`, `repos unassign …`, `repos aside <name>` | R4 to R6 | RA-01, RA-02 |
| `agent-platform repos list --wg <wg>` | the sealed list until RA-05, R7 from then on | RA-02, RA-05 |
| `agent-platform repos allow`, `disallow` | until RA-05 as today, then an error that names `repos assign` and `repos request` | RA-05 |
| `agent-platform repos cutover [--wg] [--exclude <name>] [--confirm]`, `repos publish` | R9 to R11, R26 | RA-03 |
| `agent-platform repos rules <name> [--protected-branch …]` with the options `wg settings` has today | R12, R13 | RA-04 |
| `agent-platform repos request <name> --wg <wg> [--reason]`, `repos requests`, `repos decide <id> --assign` or `--refuse` | R14 to R18 | RA-08 |
| `agent-platform org admit`, `org invite`, `wg grant` | print the gain and ask before they send | RA-02 |

### 9.2 Web

One category page "Repositories" of the organization at `/o/:org/settings/repositories` (E-61, ADR-642), calm (E-70): one summary line, a short list, everything else behind "Show all".

| Page or part | Content | Package |
|---|---|---|
| `/o/:org/settings/repositories` | "New repositories", open requests, all repositories | RA-01, RA-08 |
| `/o/:org/settings/repositories/:id` | workgroups, people, rules | RA-02, RA-04 |
| `/o/:org/settings/repositories/cutover` | the proposal; removed by RA-10 | RA-03 |
| workgroup settings, `/o/:org/w/:wg/settings` | the part "Repositories" shows the assignments and "Ask for a repository"; the parts that moved link to the repository | RA-02, RA-05, RA-08 |
| members page, admission and invitation | the gain by workgroup, before the confirming button | RA-02 |
| task page | the waiting card with "Release to this workgroup" for an admin | RA-05 |
| pull request, repository and owner pages | unchanged in form, filtered by the API | RA-07 |

The frontend reads the Agent API alone.
It never filters by itself, and it never receives a name it does not show.

## 10. Rollout

### 10.1 Order

The numbers are names, not the order.
The order is:

RA-01 → RA-02 → RA-03 → RA-04 → RA-08 → RA-05 → RA-06 → RA-07 → RA-09 → RA-10, then RA-11 and RA-12.

RA-08 comes before RA-05, because a held task needs a request an admin can decide.
RA-05, RA-06 and RA-07 follow each other in directly following releases; until RA-07 the detours of the read routes stay open as they are today.
RA-06 waits until the cutover of every workgroup is `done` (section 10.4), and until no open merge grant, no open merge order, no merge rule, and no `off`, record or task link of a pull request not known as merged or closed is ambiguous without being settled (section 2.14).

| Stage | What decides | Open detours |
|---|---|---|
| before RA-05 | as today: the sealed list on the device | all of today |
| after RA-05 | the hub, for every operation of a task | hub executors, read routes, deploy targets |
| after RA-06 | also the hub's own work | read routes, deploy targets |
| after RA-07 | also every way out | deploy targets, wide tokens, minting on devices |
| after RA-09 | also rollouts of a named target | unnamed deploy targets, wide tokens, minting on devices |
| after RA-10 | every rollout | wide tokens, minting on devices |
| after RA-11 and RA-12 | also the tokens themselves | what `threat-model.md` calls not closable |

What each package closes, by the numbers of `threat-model.md`:

- **RA-05:** T1, T2, T4 to T8, T10, T12, T45, T57, T59, T60, T68, T74, T75, T77 and T78; T3 and T9 for the operations of a task; T22 for operations; T67 for `web.request`.
- **RA-06:** T13, T14, T20 to T23, T27, T28 and T76; the rest of T9; T25 together with RA-07; the order in T72.
- **RA-07:** section 4 of the threat model, T29, and the page in T72.
- **RA-08:** T44.
- **RA-09:** T24 for a target that names its repository, and RA-10 for the others.
- **RA-11 and RA-12:** the rest of T3, and the manipulated device.

No single package protects a repository.
**Once RA-05 to RA-09 are deployed**, the hub decides the operations of tasks, its own work, every read route and way out, and the rollout of every target that names its repository.
Still open then:

- the rollout of a deploy target without a named repository, until RA-10 (T24);
- tokens of the reader App and of the controller of checks that reach more than one repository, until RA-11 (T3);
- the minting of tokens on devices, so a manipulated device can pass the decision, until RA-12 (section 6 of the threat model, point 6);
- for good, what the threat model calls not closable, for example a key from the vault used in a VM (T67) and copies made before.

### 10.2 Before the cutover

1. The runner release that sends `repositories` with the fork and understands `enforced` is on every active device, one that served a session in the last 7 days (RA-02).
   A device without it would be refused `runner_outdated` from RA-05 on, so the cutover waits for it.
2. The uses are collected for at least 14 days (section 2.7).
3. Every workgroup's list is known.
   The web client and the command line publish after every save and when a person with the right opens the workgroup, and the admin page publishes for every workgroup whose newest event is not published yet: an admin's client can open every workgroup's settings.
   No device publishes, as with the merge constraints (E-88).
4. Admins have seen the proposal, its unresolved names and the differences of rules, have taken out what they do not want, and have confirmed the proposal of every workgroup once (section 2.9).

The condition for releasing RA-05 to an environment is a query with the result 0 there, the sum of:

- not archived workgroups whose list state is `unknown` or `disputed`;
- not archived workgroups without any confirmation; one of an older version is enough, and a later change requires no new one (section 10.3);
- pairs of a proposed repository and a contributing workgroup without current and undisputed constraints (section 2.8), unless an admin set the rules of the repository (R13); a published list alone does not prove them;
- rule rows of a proposed repository with an entry in `undecided`, because a missing choice or stopped merges would interrupt somebody's work (R13 empties `undecided`, because it sets every rule);
- active devices without the runner release.

### 10.3 The cutover

The migration of RA-05 only creates `hub.repository_cutover_state` with one row per workgroup (section 2.9); it assigns nothing and takes no lock a route waits for.
The job `repositories.cutover` starts with the hub and works in short transactions, one after the other and never two at once.
No transaction holds locks of two workgroups, and none works on more than one workgroup or one batch of rules.

1. **Its steps.**
   - **Freeze**, one transaction per workgroup, in the order of the workgroup IDs.
     It locks the row of `hub.repository_cutover_count`, then the row of the state, and reads the published list, the newest confirmation and the entries with their exclusions.
     It stores the result of point 2 in `repository_ids` and sets `frozen`.
   - **Rules**, once every workgroup is frozen or the bound below has passed: point 3, at most 50 repositories per transaction.
     A workgroup's `rules_version` is stored with its first batch; a batch that finds another version starts that workgroup's rules again.
     Each batch sets `computed` of its repositories (section 2.10).
   - **Assign**, workgroup by workgroup, at most 50 repositories per transaction.
     It takes the workgroup's advisory lock for requests first (section 4.5), then the row of the state, inserts the assignments, ends the requests they answer and moves `position`.
     Its inserts raise `generation` like every other one.
     The rules already rest on the frozen set, so where both numbers were equal before, the batch raises `computed` with it.
   - **Done**, one transaction of its own per workgroup, checks once more and then sets `done` and `applied_at` of the confirmation.
     It takes the advisory lock for requests, the row of `hub.repository_cutover_count`, the row of the state, the advisory lock of the publication of constraints, and the workgroup's row of `hub.scope_head` with `FOR SHARE`.
     A settings save raises that last row (`src/agent_hub/events/store.py`), so neither a save nor a publication commits between check and activation.
     It activates only when `rules_version` is the present one **and** every repository assigned to the workgroup has an effective rule row with `computed` equal to `generation`.
     Otherwise nothing is activated: the job computes the rules of this workgroup's repositories again, in batches, and then tries again.
     R4, R5 and R18 to this workgroup take the advisory lock for requests too, so none commits in between.
     One to another workgroup may, also between this check and the commit of `done`: both numbers are equal at the final check, not necessarily at the commit.
     Nothing is locked against that, because it needs no order.
     The later assignment makes the rules of that repository incomplete from its own commit on, and until they are computed again every merge there also asks the current constraints of all contributing workgroups (section 2.10).
     From the commit of `done` on the hub decides for this workgroup.

   Until `done` the assignments decide nothing and today's place decides, so a half-assigned workgroup is never enforced and nobody is interrupted.
   After a restart the job goes on at `state` and `position`; a second process finds the row changed and does nothing twice.

   **The job never waits for the audit lock.**
   - Every transaction of the job takes the global audit lock as its last lock and without waiting (`try_audit_lock`, `src/agent_hub/audit/chain.py`).
     While another transaction holds it, the step is rolled back and tried again.
   - A settings save holds the audit lock before it asks for the row of `hub.scope_head` (`src/agent_hub/events/store.py`), and a publication of constraints asks for the audit lock while it holds its own advisory lock.
     So `done` may wait for either of them, but neither of them ever waits for a transaction that waits for the audit lock, and no cycle can arise.

   **No step waits for ever.**
   - A step that fails or finds a lock taken is tried again after a short pause, and the job goes on with the other workgroups in between.
   - **Freeze:** the rules start once every workgroup is frozen, at the latest 10 minutes after the first freeze.
     For a workgroup that is not frozen by then they are computed from its newest confirmation, which its freeze only narrows.
     Its later freeze raises `generation` for its set, because the confirmation may be a newer one by then.
   - **Done:** a workgroup not `done` 10 minutes after its last assignment is put aside and tried once a minute, after all others.
   - In both cases the admins get the notification `repository.cutover_stuck` with workgroup, step and reason, once per workgroup and step.
     The page of the cutover shows the same until the workgroup is `done`.
   - Nobody is interrupted meanwhile, because the workgroup is decided as today.
     These times bound the waiting of the job and end no transaction; the limits below stay as they are.

   **What a route does meanwhile.**
   - R4 and R18 assign at once, in every state.
     Their transaction raises `generation` of the repository, so a stricter workgroup counts from its assignment on, also when the batch of rules has run already (section 2.10).
     A batch skips a repository that is assigned already.
   - R5 removes at once, in every state, and what it removed is not assigned again.
     Freeze and batches read the removals under the lock R5 takes too, and leave out every ID whose newest row was removed after `confirmed_at` of the applied confirmation.
     A repository whose batch has not run yet has nothing to remove, so R5 answers `404` as always; after the batch it removes the assignment.
   - R9 changes the stored list.
     Before the freeze this narrows the set, afterwards it assigns nothing and takes nothing away.
   - R11 and R26 work as before until the freeze; from then on the set is decided and they answer `409 applied`, the answer they have after every cutover.
   - R20 and the registration read the state without a lock (section 4.2); an ask opens a hold only after `done`, when the job is finished with the workgroup.

   **The bound.**
   - A freeze reads the entries of one workgroup, at most 1,000 repositories; every other transaction writes at most 50 assignments or 50 rules.
     A freeze after the first batch of rules also raises `generation` of those repositories, in one statement.
   - Each statement stays within the default maximum, and each whole transaction, from its first lock to its commit, within 50 ms, at the size of section 10.4.
     So a route that meets the job waits for one such transaction at most, not for the cutover, and its answer stays within its maximum.
   - The lock on `hub.repository_revision` (section 2.6) is held by an assigning transaction for the same short time.
   - If the measurement shows more, the batch gets smaller; the limit is never raised, and no route answers with a timeout or an error instead.
   - A workgroup with more than 1,000 confirmed repositories is measured at its own number before RA-05 is released.
2. **It applies the newest confirmation of each workgroup, and only narrows it.**
   It inserts one assignment with `origin = 'cutover'` per ID of the frozen set, and sets `applied_at` on confirmation and entry.
   The freeze takes the set from `repository_ids` of the confirmation and leaves out:
   - what an admin excluded since;
   - what an admin removed from the workgroup since (R5), by its stable ID;
   - what the newest published list no longer names; an empty list names everything, and a disputed one takes nothing away;
   - a record that is gone.

   Assignments admins made before stay.
   Another `digest` than the confirmed one does not matter here: a settings save or the first use of another repository takes nothing from the workgroup.
3. It sets `effective_at` on the rule rows, computed with the strictness of section 2.10 from the workgroups that hold the repository in their frozen set or as an assignment; a row an admin already set keeps the admin's values.
   This comes before the first assignment of the cutover, so no workgroup is `done` while a repository of its set has no rule in force.
   - Each batch reads today's constraints of every contributing workgroup again; unknown ones leave the rules `undecided`, and the hub's merges there are refused for every workgroup (section 2.10).
   - Until a workgroup is `done`, a merge for it needs the effective rule **and** its own constraints of today, so a save in this time weakens nothing.
     This holds for a repository without an effective row too: there its own constraints decide alone, as today.
   - Computing a row again before all its workgroups are `done` only makes it stricter or `undecided`; the contribution of one that is `done` stays as it was activated.
     Only the publication that ends an `undecided` of section 2.10 replaces unknown values by the real ones.
4. **What is new since the confirmation is never assigned.**
   It is reported to the admins once the workgroup is `done`, and from then on follows the normal rule: a new repository for the admins, and a request once somebody asks for it or a task needs it.
   So a repository first used after the confirmation waits for an admin's release: the task is held with a request and goes on by itself after the release (section 4.5).
5. **Only a workgroup that was never confirmed gets nothing**, apart from assignments admins made.
   The condition of section 10.2 excludes it at a release; the cutover does not stop on it, because that would hold up everybody; its frozen set is empty, and the admins are told.
6. With `done` it counts, per workgroup, the assignments made, the entries left out with the reason and the new ones into one audit row, with the ID and the digest of the confirmation.

A name of a published list without a record is not assigned.
It is shown to the admins as unresolved, before and after the cutover.

A repository only a person's own account reaches and that no task used while the uses were collected is not part of the proposal: listing such an account would show the organization the person's other repositories.
Its first use after the cutover is held and can be released in one step.

### 10.4 How it is verified

"Reach before equals reach after plus what admins took out or did not confirm", per workgroup and repository:

- **Test:** a database with confirmed workgroups of the list states `empty` and `listed`, a shared repository, a renamed one, an unresolved name, an excluded entry and an archived workgroup runs the cutover; for every pair the test compares today's rule (`WorkgroupSettings.allows` and the reach of the connection) with `decide`.
- **Test of the confirmation:** each of these happens between the confirmation and the freeze of the workgroup, and also at the same time as the freeze, in both orders:
  - a settings save that changes no repository, and the first use of another one: every confirmed entry is assigned, and nothing new;
    a task that uses the other one again is held and goes on after an admin's release;
  - a publication that adds a private repository: the confirmed entries are assigned, the new one is not and is reported to the admins;
  - a publication that no longer names a confirmed repository, and an exclusion by an admin: that one is not assigned, all others are;
  - a second publication that makes the list disputed, and a save nobody published yet: the confirmed entries are assigned;
  - a workgroup that was never confirmed gets nothing, the admins are told, and the other workgroups get theirs.
- **Test of a removal:** an admin assigns a confirmed repository with R4 and removes it with R5, before the confirmation, between confirmation and freeze, between freeze and batch, and after `done`; also at the same time as freeze and batch, in both orders.
  - A removal after the confirmation is never undone by the cutover, also after a rename of the repository and without an entry in the proposal.
  - A repository assigned by its batch first and removed afterwards stays removed, also after a restart of the job.
  - An explicit R4 after the removal assigns it, before and after the cutover, and it stays assigned.
  - A lifted exclusion with a new confirmation lets the cutover assign it.
  - **Across the deployment of RA-03:** the removal commits with RA-02 alone, while the migration of RA-03 runs, by a process of the older version after the migration, and at the same time as the first computation of the proposal, in both orders.
    Each time the entry is excluded before the first confirmation is accepted, and the cutover does not assign it.
- **Test of unknown constraints:** a workgroup of a shared repository has constraints that are missing, stale or disputed, with a current published list.
  - The release query is not 0; after the publication or after R13 it is.
  - The hub refuses every merge in the repository with `merge_criteria`, for every workgroup.
    One R13 of an admin ends that, for the workgroup with the unknown constraints once it is `done`.
- **Test of a late assignment:** after the batch of rules of a repository, R4 and R18 each assign it to another workgroup that protects one more branch, and once to one whose constraints are disputed.
  This happens before the batch of assignments, between it and `done`, at the same time as `done` in both orders, and after the `done` of either workgroup while a third is not `done`.
  - No merge into that branch passes from the commit of the assignment on, for no workgroup, before and after the rules are computed again; with disputed constraints no merge of the hub in the repository passes.
  - No workgroup becomes `done` when the final check finds `computed` below `generation` in one of its repositories.
  - R4 assigns a repository of the workgroup to a stricter one, and commits after the final check and before the commit of `done`: neither waits for the other, and `done` holds.
    From the commit of R4 on every merge there needs the constraints of the stricter workgroup too, before and after the rules are computed again.
  - The batches of the cutover alone never make a rule row incomplete, and a removal by R5 weakens no value.
  - An assignment after the last `done` changes no rule.
- **Test of the waiting:** a workgroup whose freeze always fails, and one whose `done` always finds the audit lock taken, stop no other workgroup; the admins get one notification for each, and both go on once the cause is gone.
- **Test of a settings change at the activation:** a save that protects a branch commits before the rules, between the rules and `done`, and at the same time as `done`, in both orders, with and without its publication.
  When the save commits before `done`, no later merge for that workgroup into that branch passes on the older values, before `done` or after it.
  No run deadlocks, also with a save, a publication and `done` at the same time in every order of their locks.
- **Test of the lock order:** R4, R5 and R18 change an assignment while the job assigns, R4 and R18 one with an open request, in both orders: once to the workgroup the job works on, also a repository of the same batch, and once to another one.
  R13 sets the rules of a repository while a batch of rules, a batch of assignments and R4 work on the same one, in both orders, with and without a contribution row.
  No run ends in a deadlock; the one that comes second waits for one transaction at most, an assignment exists at most once, and the request of an assigned repository ends as `assigned`.
- **Test of the lock order of R28** (section 2.14): at the same time run two requests that name the same pull requests in opposite order, and one request with new reviews of two of them.
  - The same with records of the old and the new list entry of one repository, in a core repository and outside, with a registration that holds the audit lock, and with a save of the merge rule an item names.
  - The same with the close and the reopen of a task whose pull requests the items name, in one repository and in two, and with a read that writes these pull requests.
  - The same with two requests that answer "none of these" and release overlapping claims in opposite order, by tag and without one, for both runs of a pull request outside the core repositories.
    Beside them `operations.expire` ends the operations of the same claims, also in the opposite order, and the outbox ends one of them.
    After the commits and one pass of `repositories.claims` none of these claims is live.
  - One of the two requests, or `operations.expire`, holds a claim the other request skips, is rolled back and is never repeated: the job releases the claim, also when the hub stops between the commit and the pass.
    The same when a push moves the head of the pull request, a new link is made or the workgroup gets a new epoch between the commit and the pass: the claims of the old head are released, by the stored selection.
    `claims_released_at` stays NULL as long as one of them is live.
    A second R28 replaces the answer while the job holds it, in both orders.
    An answer with more claims than one transaction releases is finished by later passes, and 50 answers that cannot be finished yet hold no newer one up.
    A claim whose registration began before the answer and commits between the answer and the pass is released.
    A claim that began after the answer stays live, a replaced answer releases nothing more, and a second pass changes nothing.
  - No run ends in a deadlock, R28 never waits for the audit lock, and each place has one deciding review and each repository and base one active rule.
- **Test of the states:** the job is stopped after every single transaction and started again.
  In each state R4, R5, R9, R11, R18, R20, R26 and the registration answer as section 10.3 says, and at the end the assignments are those of a run without a stop.
  A workgroup that is not `done` is never enforced and gets no hold; one without a row in `hub.repository_cutover_state` is enforced.
- **Measurement against the maximum of each endpoint** (ADR-4525), with 200 workgroups of 1,000 confirmed repositories each and 50 open requests in the workgroup the job works on:
  - every statement of every step alone, and every transaction from its first lock to its commit, within the bounds of section 10.3;
  - R4, R5, R9, R11, R13, R18, R20, R26, a settings save, the publication of constraints and the registration, each single request while the job runs, for the workgroup it works on and for another one: every answer within its maximum;
  - R27 for each kind, and R28 with 50 items of each kind, once naming a repository and once with "none of these", each single request, also while the job that fills `repository_id` runs: every answer within its maximum;
  - R28 with 50 rows of `hub.pull_record_pull` that hold 10,000 reviews each, then a new review and every read of the head's reviews and blockers there, with five superseded rows on one pull request: every answer within its maximum;
  - two requests R28 with 50 records each and "none of these" at the same time, whose claims overlap in opposite order, by tag and without one, while `operations.expire` ends operations of the same claims: every answer within its maximum;
  - R28 with 50 items "none of these" while the job `repositories.claims` holds answers, among them those of the same items, each with 100 claims to release: every answer within its maximum, and every transaction of the job within 20 ms;
  - the save and every read of the merge rules with 200 active rules, 100 ambiguous and 100 superseded ones, and 100,000 active rows with the default values beside them: every answer within its maximum.
- **Measurement of the audit lock:** how often `try_audit_lock` succeeds for `done`, with the audit writers of a busy hub at the same time, because a try can find the lock held nearly every time (`src/agent_hub/audit/chain.py`, `brief_audit_lock`).
  - Recorded are tries and successes, and the time from the last assignment to `done` per workgroup.
  - RA-05 leaves its pull request only when every workgroup is `done` within the 10 minutes of section 10.3; otherwise the step is changed, never a limit.
  - In operation `repository.cutover_stuck` covers a lasting failure, with the held audit lock as its reason.
- **Query before:** `repository_ids` of the confirmations, per workgroup the sorted IDs and their number, kept in the release note.
- **Query of the end:** the number of rows of `hub.repository_cutover_state` that are not `done` is 0; RA-06 is deployed to an environment only then.
- **Query after:** the active assignments per workgroup.
  Both must be equal, apart from what section 10.3 leaves out and what admins assigned in between, which the query names.
- **In operation:** the number of new holds per workgroup in the first 24 hours; a hold on a repository that was confirmed and not left out is a defect of the cutover and is looked at.

### 10.5 The way back

**For every package:**

- A single defect is repaired forward; a revert is for a defect of the package itself.
- The way back is a pull request that takes back the part of the package the table below allows.
  Tables, columns and their rows stay, and nothing is deleted.
- **A revert never opens what a deployed package closed.**
  The check of a package is its floor and stays in every revert, also in one of an earlier package.
  A defect in the floor is repaired forward; until then the place refuses, or answers `404` to everybody but admins.
- Whoever is refused wrongly by the floor is helped by an assignment, one step of an admin.
- **Order.**
  One package is reverted alone, and the later ones stay: they read the records, the assignments and the decision of RA-01 and RA-02, which stay, and they only narrow.
  Where two have to go, the newer one goes first: RA-09, RA-07, RA-06, RA-05.
- What fills `repository_id` (triggers and jobs) is never part of a revert, because a row without it is shown to admins only.
- After RA-10 there is no way back for RA-05 and RA-06, because the old places are written no more.
- The hub is not rolled back to a version before RA-05: the runners take its answers for no decision (section 4.2), so operations would stop.

| Package | The floor, which stays | What a revert may take back |
|---|---|---|
| RA-05 | records, assignments, S1, cutover state and its job; R20 with `enforced: true`; the binding registration (1) | waiting, notices and the hub's mirror for operations |
| RA-06 | the decision before the start and before the last write of every executor, and for every read of a device | the new keys: settings, grants and orders by repository |
| RA-07 | the filters with their register, and `404` without reach | the stored figures and their job |
| RA-09 | the check of release and assignment before a rollout; targets made by admins only | copies for further workgroups, and the pages |

1. Also the decision before the hub's provider orders a token, and the refusal of a vault item in `web.request` to GitHub.

**Test of every revert:** the attacks of `threat-model.md`, section 7, of all packages deployed by then run against the reverted code, and each is still refused.

**RA-05**

- Check after deployment: section 10.4.
- **No revert returns to the sealed list.**
  `hub.repository_cutover_state` stays, `enforced` stays `true` for every workgroup that is `done`, and no device reads its list again; an empty one would open every repository to the operations of a task, new ones included, and undo what RA-06 to RA-09 closed.
- **Taken back is how a missing assignment is handled.**
  Without the waiting the hub answers `refused` instead of `held`: the operation ends with `repository_not_released`, and its request stays with the admins.
  Open holds end as `ended` in the migration of the revert, and `waiting` becomes 0.
- Without the mirror for operations the runner reads from GitHub, after the same ask.
- **The rules stay.**
  The rows of `hub.org_repository_rule` keep `effective_at`, and their readers belong to RA-04, so a value set since the cutover, such as `auto_merge` off, still decides.
  `409 moved` of the old route belongs to RA-04 as well.
- **After RA-06 to RA-09** nothing of them changes, because they read the assignments alone.

**RA-06**

- Check after deployment, each a query with the result 0:
  - pull requests with an `off` on a live link before and without `off` in `hub.repository_pull_merge`;
  - pull requests with `off` there and a live link without it;
  - open merge grants without `repository_id` that are not listed to the admins;
  - merges, check starts and dispatches since the deployment without a decision in their audit row.
- In the first 24 hours the refusals `not_released` of the hub's own work are listed per workgroup; one on a repository the workgroup used before is a defect.
- The revert reads `hub.pr_link_auto_merge`, grants and orders per workgroup again, and each row passes the decision by its `repository_id` as before the revert, never by its name.
  A row without one grants nothing, and its `off` still holds (section 2.14).
  Both were written all the time (sections 2.14 and 2.15), so no `off`, no grant and no order made since is lost, and auto-merge merges nothing that was switched off.
- The revert is deployed only while the first two queries are 0.
- `hub.auto_merge_state` is stale after the time without writes.
  So the migration of the revert writes state, reason, both keys, attempt and refusals of `hub.repository_pull_merge` back to the row of each live link (`repository_off` becomes `workgroup_off`); a running attempt and the refused ones are not forgotten.
- A grant that was ended as a double (section 2.14) stays ended; the revert's description names them, and an admin or a merge manager sets them again.

**RA-07**

- Check after deployment:
  - in an organization made for the check, a member without an assignment gets from every route of the inventory the answer of an empty organization;
  - the figures of the set `everything` equal the totals of before;
  - no set in use is without figures 10 minutes after the deployment;
  - every route and statement is within its maximum at the hub.
- The filters are never taken back: a route that shows too much is repaired forward, and until then it answers `404` to everybody but admins.
  A revert takes back the stored figures alone; the pages then show "being updated" in their place, and no figure of the whole organization goes to a member.
- Nothing people wrote is lost: the package writes derived figures only.
- The mapping of a GitHub owner (section 5.7) is a pull request of its own and is not reverted with the rest, because two open requests for one owner would break the old unique index.
- An export made in the new format is restored by a version that knows the format.

**RA-09**

- Check after deployment: every active target has an active release for its workgroup, their number equals the number of active targets before, and one rollout in the development environment passes.
- `hub.deploy_target` keeps `wg_id` and its own sealed body, also for a target made since: that is the copy of its first released workgroup.
  So the reverted code rolls out for that workgroup, while it has the release and the assignment; the other released workgroups lose the target until RA-09 is back.
- The old statements do not know a removed release.
  Therefore the migration of the revert, beside the check that stays, retires every target whose first workgroup has no active release or no assignment of the named repository, and its description names them.

## 11. Work packages

Every package is one or more pull requests with their own reviews, tests with 100 % coverage against a real PostgreSQL and GitHub mocked, response times measured and documents updated.
Tables, columns and types are those of section 2, routes those of section 8.

### RA-01 Repository records of the organization and their discovery

- **Goal:** the organization knows every repository its connection reaches, by ID.
- **Modules:** new area `src/agent_hub/repoaccess/` (`records.py`, `discover.py`, `sync.py`, `routes.py`, `jobs.py`, `signals.py`, `notification_kinds.py`), `src/agent_hub/github_access.py` (IDs of the installed repositories), `src/agent_hub/webhooks/relay.py` (signal).
  For the entries (section 2.14) also `src/agent_hub/pulls/sync.py`, `src/agent_hub/pulls/store.py`, `src/agent_hub/automerge/store.py` and `src/agent_hub/personwaits.py`.
- **Tables:** 2.2, 2.3, 2.4; `repository_id` in `hub.core_repo` and in every table that refers to it (2.14).
- **Routes and rights:** R1 for admins only, R6.
- **Command line and web:** `repos org`, `repos aside`; the page with "New repositories".
- **Migration and backfill:** the tables; the first `repositories.sync` fills the records at the start of the hub; `hub.core_repo.repository_id` gets the ID GitHub gives for the listed name in that read, because the list names it by its present name.
  The stored `github_id` alone sets nothing; where it is another ID, the entry ends and a new one gets the ID (section 2.14).
  The tables that refer to the entry get their own column and its trigger; of the rows from before, only the pure copies of GitHub are read again, and all others stay NULL (section 2.14).
  Records of the first run are marked as known (`first_seen_at` = time of the migration) and send no notification.
- **Acceptance:** a repository created at GitHub appears within 10 seconds by the event and within 5 minutes without it; a rename keeps the ID and resolves both names; a deleted and recreated name gets a new record; a partial list marks nothing as unreachable; a fork in the installation gets its owner's ID and no parent; two organizations with the same repository have two records.
  A listed name that another repository takes over ends its list entry and starts a new one, and no older row moves to it; the same when the entry has only the `github_id` of an earlier read.
  An entry unlisted before the migration holds pull request 7 of a repository, another repository takes the name, and the list names it again:
  the name gets a new entry, and its pull request 7 has a row of its own, without a review, responsible task or counter of the old one.
  An `off` or an open wait for a person at the old row holds the new one until a person ends it in one step.
  An entry that got its ID after the migration, is unlisted and is named again while the name resolves to the same ID is listed again with its pull requests.
  After a full read of the repository, an `off`, a record, an order and a task link from before the entry had its ID still have none, also after a change of the setting; a pull request, check and right read again have it.
  Responsible task, `claimed`, review counts, blockers, to-dos and every decision about a merge are the same before and after the deployment, with every older row still without an ID.
- **Depends on:** nothing.
- **For users on the day:** admins see a new page; nothing else changes.

### RA-02 Assignments, prepared reach and the admin views

- **Goal:** assignments can be made and seen; the reach is prepared; the use of today is recorded.
- **Modules:** `repoaccess/assignments.py`, `decision.py`, `reach.py`, `gain.py`; `src/agent_hub/operations/register.py`; runner `operations/pipeline.py`, `operations/checks.py`, `sync/`.
  For the fork (section 4.2) also runner `github/fork.py`, `precheck.py`, `access.py`, `merge_base.py`, `commit.py`, `push.py`, `branches.py`, `pulls.py`, `rebase.py`.
- **Tables:** 2.5, 2.6, 2.7; records with `state = 'fork'` (2.2).
- **Routes and rights:** R2 to R5, R7, R8, R20 with `enforced: false`; `repositories` in the registration, recorded only.
- **Command line and web:** `repos show`, `assign`, `unassign`; the page of a repository; the gain on every admission.
- **Migration and backfill:** tables and triggers; the uses from the clear names of section 2.7.
- **Acceptance:**
  - for random histories of memberships and assignments the prepared answer equals the one computed from the sources, also between a change and its rebuild;
  - a removed assignment, membership or admin role is refused in the next request while the rebuild is stopped;
  - all pages of the gain together with the reach before equal the reach after the admission, also while the reach row is stale;
  - the gain is one statement within the default maximum with 50 workgroups of 1,000 repositories each, all of them already reached;
  - a gone or unreachable record is `not_released` for a workgroup and a member by the decision and in no list, and allowed again once the connection is back;
  - a write through a fork is asked after the routing and registered with fork ID, parent ID, owner and account, also for a fork made during the operation, and no fork enters the uses;
  - `github.rebase` without `upstream` asks for the parent with ID and `read` before its first access to it, and the registration holds both entries;
  - the decision of a person for `write` is refused for a person who only reads the workgroup with the assignment, who writes only in another workgroup, whose workgroup is archived, or whose access is only `inherited`; it is allowed for a writer there and for an admin without any assignment;
  - a registration and the removal of an assignment, an access, a membership or an admin role, or the archiving, run against each other in both orders: none commits after the removal, and no pair deadlocks;
  - an operation runs unchanged when the ask fails, because nothing is enforced yet;
  - R4 and R5 work without the tables of RA-03, and every removal stays in `hub.workgroup_repository` with its time (section 2.9).
- **Depends on:** RA-01.
- **For users on the day:** admins see who reaches what and what a person gains; an assignment has no effect yet, and the page says so.

### RA-03 Cutover proposal

- **Goal:** admins see what every workgroup will reach, correct it and confirm it.
- **Modules:** `repoaccess/lists.py` after `mergepolicy/constraints.py`, `repoaccess/proposal.py`; web `core/wg-settings/settings.ts`; `src/agent_platform/wgsettings.py`.
- **Tables:** 2.8, 2.9.
- **Routes and rights:** R9 to R11, R26.
- **Command line and web:** `repos cutover`, `repos publish`; the page of the cutover.
- **Migration and backfill:** the tables and the trigger on `hub.workgroup_repository`; the first computation takes over the removals made since RA-02 as exclusions, before anything can be confirmed (section 2.9); workgroups without a `settings.workgroup` event are `empty` at once; the job `repositories.proposal` recomputes after every change and every 5 minutes and keeps exclusions.
- **Acceptance:** the four list states; an unknown list is never shown or applied as empty; a stale or foreign event is refused as with the merge constraints; an exclusion survives a recomputation; the stored counts and the digest equal the entries after every change.
  A version that changed since the page was read is not confirmed; a member, a session and an admin's session cannot confirm; a publication after a confirmation leaves the confirmation as it is and shows the difference.
  A removal before, during and after the deployment is an exclusion before the first confirmation (section 10.4).
- **Depends on:** RA-01, RA-02.
- **For users on the day:** nothing; admins see the proposal and confirm it.

### RA-04 Repository rules at repository level

- **Goal:** each repository has one set of rules with today's values.
- **Modules:** `repoaccess/rules.py`; `src/agent_hub/mergepolicy/`, `src/agent_hub/automerge/`, `src/agent_hub/merging/`; runner `operations/settings.py`, `operations/checks.py`, `github/automerge.py`.
- **Tables:** 2.10.
- **Routes and rights:** R12, R13.
- **Command line and web:** `repos rules`; rules on the page of a repository; differences on the page of the cutover.
- **Migration and backfill:** the table; the proposal job computes rows with `effective_at` NULL from `hub.wg_merge_constraints`, `hub.wg_repository_list` and `hub.auto_merge_release`, and recomputes them until an admin sets one.
  Readers of merge rules take the effective row **and** the workgroup's own current constraints until the workgroup is `done`, and only the workgroup's own without an effective row (section 10.3).
  No row is effective before RA-05, so nothing changes before.
  `hub.org_repository_contribution` gets its rows and its trigger, which raises `generation` at every change until RA-05 brings the state of the cutover.
- **Acceptance:** missing, stale and disputed constraints each leave the six rules undecided.
  Every path that changes an assignment raises `generation` in its transaction (section 2.10).
  One workgroup gives identical values; each row of the strictness table has a test; every difference is named; a value that would stop the hub's merges for another workgroup is undecided until an admin sets the rules; an admin's value is never recomputed.
  Where R20 answers `enforced: false`, a merge needs the effective row and the workgroup's own current constraints; the stricter of both decides.
- **Depends on:** RA-03.
- **For users on the day:** nothing.

### RA-08 Access requests

Deployed before RA-05.

- **Goal:** ask, decide, audit; with RA-05 also resume.
- **Modules:** `repoaccess/requests.py`, `repoaccess/resolve.py` (jobs `repositories.match` and `repositories.resolve`), `notification_kinds.py`; `src/agent_hub/audit/actions.py`, `audit/detail_schemas.py`.
- **Tables:** 2.11; the kinds of section 7.3 in `notification_kind_check`.
- **Routes and rights:** R14 to R18.
- **Command line and web:** `repos request`, `requests`, `decide`; "Ask for a repository"; the list of open requests.
- **Migration and backfill:** the table; nothing to fill.
- **Acceptance:**
  - the answer to a requester is byte for byte the same for an existing, an unknown and a deleted name;
  - duplicates join;
  - no session can decide, also not of an admin;
  - a request for a foreign workgroup is `404`;
  - deciding assigns and ends the request in one transaction;
  - a request lapses 14 days after it was made, however often it was joined, and a withdrawn or lapsed name can be asked for again;
  - a released public name gets its record from the job alone, and no device sends a request to GitHub for it;
  - a released name the hub cannot see is assigned with the ID an admin enters.
- **Depends on:** RA-02.
- **For users on the day:** members can ask for a repository; an assignment takes effect with RA-05, and the page says so.
  No operation waits yet, so `waiting` stays 0 until RA-05.

### RA-05 The cutover and the hub's access decision

- **Goal:** from here on the hub decides for every operation of a task, and empty means nothing.
- **Modules:**
  - hub: `repoaccess/decision.py`, `repoaccess/holds.py`, `repoaccess/cutover.py` (the job `repositories.cutover`); `operations/register.py`; `src/agent_hub/notices/` (kind `repository`); `src/agent_hub/dfx_app/provider.py`;
  - hub, the reads for an operation (section 6.2): `ghmirror/`, `contexts/`;
  - runner, vault items in `web.request` (`vaultuse/`): refused to the hosts of GitHub;
  - runner: `operations/pipeline.py`, `operations/hold.py`, `github/precheck.py`, `github/app.py`, `github/repos.py`, `github/watch.py`, `github/automerge.py`, `github/stand_in.py`, `github/rebase.py`, `contexts/outcomes.py`.
- **Tables:** 2.12, `hub.repository_cutover_state` (2.9) and `hub.ambiguous_repository_none` with the job `repositories.claims` (2.14); the kind `repository.cutover_stuck` in `notification_kind_check`; the columns of 2.14 marked RA-06, which decide nothing yet; assignments and effective rules by the job of section 10.3.
- **Routes and rights:** R19, R27, R28; R20 with `enforced: true` and the registration binding, for every workgroup that is `done`.
- **Command line and web:** the waiting card; `repos list` and `wg settings` read the new place; the release of a vault item into a VM says that a key or a token can open repositories the platform does not decide on.
- **Migration and backfill:** section 10.3; `repository_id` of older rows by the proof of section 2.14, in batches by a job.
- **Acceptance:**
  - section 10.4;
  - a repository is renamed and another one takes its old name before the backfill: an older grant, order, link and use never gets the ID of the new one;
    with an ID bound to it, it gets the old repository, without one it stays NULL, grants nothing and is in R27;
  - the same when the row was written between rename and reuse;
  - the name goes to a second repository and back to the first, and the hub observed neither: a row written in between stays NULL, although the name had the same ID before and after it;
  - two repositories have a pull request with the same number and the same head: a link, grant, order or use that names only number and head stays NULL, although a stored delivery of one of them matches;
  - a row that refers to the delivery of its own event gets the ID of that delivery, and one that hangs on `hub.core_repo` does not get the ID the entry has now, also not after the reader has read the pull request again;
  - R28 accepts only a repository that bore the name or "none of these", only from an admin in person, and is audited;
  - a row of each kind settled with "none of these" leaves R27 and the release condition of RA-06, keeps `repository_id` NULL, and a later R28 that names a repository replaces the answer;
  - "none of these" for a record releases the claims of its own pull request, in a core repository and outside; where its tag is known, one of another pull request with the same head and run stays live;
    without a tag, and with one of an older epoch, the claims of the workgroup with that head and run are released, so none holds a new review comment at the same head back;
  - a repository is renamed, another one takes its name, and both have a bound merge rule under it: the rule of the repository listed now is read;
  - a repository with a release gate on `main` is renamed: the gate holds while the list still names the old name, and right after the list names the new one, before the first read of the new entry;
    it holds before and after the next save, and that save writes the new name to the row, also when no value changes;
  - a repository with a loose rule gives up its name, the list drops the name, another repository takes it, and the list names it again: the earlier entry is not listed again, and its rule never holds for the other one;
    the same when the hub observes the other repository only after the earlier entry was listed again: from then on its ID does not count, and no new row gets it;
  - an entry whose repository ID is stale, or that neither the entry nor its name gives: the hub merges nothing there itself until the read, while an admin's own merge and a person's own act go through;
  - where an ambiguous rule holds, a save with the default and one with unchanged values each store the active row with a new `set_at`;
    elsewhere, as today, the default writes nothing where no row exists, and so do unchanged values under an unchanged name, while setting an existing other rule back to the default writes;
    the same at the limit of 100 rules: the default is stored, unchanged values are stored, and a further rule with other values is refused;
  - a later R28 that names a repository with an active rule succeeds, also at the limit: the rule with the later `set_at` is active and the other one superseded, in either order and with a save at the same time;
  - every `github.*` type with an unassigned repository sends no request to GitHub that carries a credential able to open it;
  - every type of `contracts/ops/` with a field `repo` or `upstream`, `review.verdict`, `security.report`, `pull.note` and `pull.note_list` included, is refused `runner_outdated` without `repositories` and `repository_not_released` for an unassigned one;
  - `web.request` with a vault item to a host of GitHub is refused before anything is sent (`threat-model.md`, T67);
  - an account that may only read an assigned repository writes through its own fork as before, and nothing is held;
  - refused before anything is written to it: a fork of a parent that is not assigned, a fork another account owns, a record of the connection reported as a fork;
  - a fork made during the operation is asked for before the first write into it, and an assignment of the parent removed in between ends the operation;
  - `github.rebase` of a fork whose private parent is not assigned, with and without `upstream`, once with a person's account and once with a company account's App, installed on the parent and not:
    no request for a tip, a comparison or an object of the parent leaves the device, also not through the fork, and the operation is held;
  - the same operations with an assigned parent run as before and need no assignment of the fork;
  - `waiting` of a request equals its open holds after every change, for random orders of joining, assigning, refusing, withdrawing and lapsing, also at the same time;
  - one assignment ends the requests under the current and two old names of the repository, with all their holds, in its transaction;
  - with every job stopped, an assignment runs against a withdrawal and against the passing deadline, in both orders and for a request under an old name:
    request and holds have one outcome, `waiting` is 0, retries and the notice give that outcome, and removing the assignment afterwards changes none of it;
  - an operation that joins on day 13 ends with the request on day 14, and every answer named that time;
  - a withdrawal ends the holds of all tasks on the request in its transaction, each session is told once, and the same operation ID opens no new request;
  - an operation that waits for two repositories ends when one request is withdrawn, and the other request counts one less;
  - an ID an admin entered wrongly ends the operation before any content is read;
  - the same with a person's own account that reaches it;
  - a held operation goes on by itself after the assignment, after a restart of the hub, after a restart of the device and after the end of the turn;
  - a refusal ends the operation and not the task;
  - an admin releases from the task in one step;
  - a write to a public repository is held, a read is not;
  - steps and texts are the same for a private and a missing name;
  - the revert of section 10.5, also with RA-06 deployed, keeps an `auto_merge` an admin set to off since the cutover;
  - after that revert, alone and with RA-06 to RA-09 deployed, a workgroup with an empty sealed list still reaches only its assignments;
  - a runner that got `enforced: true` once for a workgroup sends nothing to GitHub for its tasks on a later `enforced: false` or without the route, and goes on as before for a workgroup that is not `done` yet.
- **Depends on:** RA-03, RA-04, RA-08, and the runner release of RA-02 on every active device (section 10.2).
- **For users on the day:**
  - nobody loses a confirmed repository, except where an admin took it out or the workgroup's own list no longer names it;
  - a repository that appears or is first used after the confirmation is closed until an admin assigns it; a task that needs it waits and goes on by itself;
  - `web.request` no longer sends a vault item to GitHub;
  - `repos allow` and `repos disallow` end with an error that names `repos assign` and `repos request`.

### RA-06 The hub's own readers and executors

- **Goal:** no work of the hub for a workgroup or a person goes round the decision.
- **Modules:**
  - executors and readers: `merging/`, `personacts/`, `automerge/`, `autofix/`, `coordinator/`, `cistart/`, `workflowruns/`, `release/`, `contexts/`, `openpulls/`, `github_access.py` (clients for a workgroup's order);
  - the other reads of a device: `contexts/`, `cistart/`, `autofix/`, `notices/`, `device/`, `analysis/`;
  - writes whose answer tells that something exists or shows a pull request: `workflowruns/`, `merging/`, `automerge/`, `release/`, `cistart/`, `contexts/`, `tasks/` (a new task, outcomes of a device), `orchestration/`, `measuring/`, `requests/`.
- **Tables:** the columns of section 2.14 decide now; `hub.repository_pull_merge` with the triggers on `hub.pr_link` and `hub.pr_link_pull` (section 2.15); no more writes to `hub.repo_watch`.
- **Routes and rights:** the changed routes of section 8.2; grants and orders by repository.
- **Command line and web:** grants and orders move to the page of the repository.
- **Migration and backfill:** `hub.repository_pull_merge` from the resolved links; the columns of section 2.14 are filled since RA-05.
  A merge grant that holds the bound ID or whose repository an admin named keeps its effect: it already names person, repository and base.
- **Acceptance:**
  - an assignment removed between request and merge stops the merge;
  - a session's request is judged by its task's workgroup, a person's by the person's decision for `write`, so a reader's merge request is refused and an admin's own merge needs no assignment;
  - a person's own act: a member with admin rights at GitHub and without reach gets from the order the same bytes as for an unknown repository, for every act;
  - a member who only reads in the workgroup with the assignment can act, and an admin acts without an assignment;
  - an assignment removed between order and write stops the write: the question answers `ended`, and `written_at` stays NULL; the same with both transactions running against each other;
  - a grant decides by `repository_id`, also after a rename;
  - an ambiguous grant, order or request lets nothing be merged, and the `off` of an ambiguous link holds the pull requests of its number in every repository that bore the name;
  - an ambiguous merge rule `review1` lets no pull request merge before Review 2 in any repository that bore the name, while `both`, `release_gate` and `repair_ignores` true of an ambiguous rule hold in each of them;
  - both hold in the same way after "none of these", until an admin sets the rule of a repository and base anew; that ends it for this repository alone, and the ambiguous row is unchanged and still holds for a second candidate;
    the same when the admin sets the default or the values the active row has already, also at the limit of 100 rules;
  - a superseded merge rule neither allows nor restricts anything;
  - a record or task link settled with "none of these" counts for no repository: a pull request still open is not merged on that review, and a new review and a new link count as always;
  - each of these in a core repository and outside: a new review at the same head and run as the settled one is stored and decides; the same one submitted twice, also at the same time, is stored once and the second is refused as a duplicate;
  - outside the core repositories a review after "none of these" gets `not_core` until a registration or a new link made the bound row: it is accepted, no record is stored and it stays a comment;
    then one of another task than the bound row's gets `other_task`, also when it is the task of the settled row, and stores nothing, unless an admin of the organization owns that task: its record is stored;
    one with another head than the bound row's is stored when a proven read of its session named that head, else it is refused with `stale_head` or `head_not_seen`, also when it is the head of the settled row;
  - a later R28 there writes one row whatever the number of reviews, no review changes its `pull_id`, and those of the current head count through the superseded row;
    a superseded row is never built, marked ready or merged, and a merge blocker in one of its reviews of the current head holds Ready and the merge of the active row, also after a new review and in `open_blockers`;
  - an active row and a superseded one with the same name and number but different tasks: a to-do of a new review opens in the task of the active row only;
    a wait for a person on either row holds the active one, and the person ends it in one step through the link;
    through a link answered "none of these" nothing ends, and the page names the new link that does;
  - a later R28 that names the repository of the replaced review leaves the new one deciding, marks the old one as superseded and counts its merge blockers; without a new one the old one counts again;
    two old reviews of one place in one request give the same result in either order, and R28 at the same time as a new review leaves exactly one of them in the place;
  - auto-merge follows the rule of the repository, and an `off` set at any place, before or after a link was made, is in the new and in the old table;
  - after the migration a later link of a pull request with an `off` is made without an error, with the same `conditions`, `set_by` and `set_at`;
    the same when its tag was named before the link, when both are written at the same time, and when `repository_id` is filled only afterwards;
  - a Review 2 of another known model on the same head is accepted, and one of an unknown model is held, from two workgroups as from one;
  - a test lists every caller of a GitHub client and requires a decision or a reason;
  - the checks and the revert of section 10.5 run on a database with values written since.
- **Depends on:** RA-05.
- **For users on the day:**
  - a merge grant is valid in every workgroup of its person that reaches the repository;
  - a person's own act on GitHub needs their reach;
  - a merge request in person needs that person's own decision for `write`, so reading in the workgroup is no longer enough.

### RA-07 The read routes and every other way out

- **Goal:** nobody learns of a repository they do not reach.
- **Modules:**
  - `repoaccess/filtered.py`, the register of the filters, and `repoaccess/figures.py`, the job of section 2.17;
  - pull requests and what hangs on them: `pulls/`, `personacts/`, `prflow/`, `records/`, `autofix/`, `automerge/`, `merging/`, `release/`, `measuring/`, `workflowruns/`, `contexts/`, `orchestration/`;
  - tasks and what counts them: `tasks/`, `sessions/` (session starts), `workplan/` (backlog), `attention/`, `boards/`, `milestones/`, `mainagents/`, `dates/`, `automation/`, `glance/`, `modes/`;
  - the operator's routes and `github-events`: `platform/`, `webhooks/`, `deliveryledger/`, `github_budgets/`, `central/`, `images/`;
  - the mapping of an owner (section 5.7): `ghmirror/`;
  - other ways out: `audit/`, `reports/`, `notifications/`, `telegram/`, `outbox/`, `stream/`, `backup/`.

  A module named in RA-06 and here has routes of both; Part 3 of `inventory.md` names the package of each route.
- **Tables:** those of section 2.17; `hub.task_attention.repository_ids`; `hub.core_pull_open_repository` and `hub.core_pull_open_repository_person`; `hub.audit.repository_id`; the two indexes of `hub.gh_owner_map` (section 5.7).
  Any further figure a page shows for the whole organization becomes a figure of the reach sets.
- **Routes and rights:** section 6.2, without `/v1/orgs/{org}/deploy-attention` (RA-09).
- **Command line and web:** a withheld figure is shown as "being updated"; otherwise no change of form.
- **Migration and backfill:** the job builds the sets in use and their figures before the readers change, so nobody meets an empty page.
- **Acceptance:**
  - every route of the inventory is tested with a member without reach, a member with reach, an admin and a session;
  - the answer without reach equals the answer in a database without the repository, compared as bytes, counts, cursors and ETags included;
  - every stored figure equals the count over the rows its reader sees, for random histories of memberships, assignments and pull requests;
  - after an assignment, a membership or an admin role is removed, and while the job is stopped, no answer holds a figure that counts the removed repository: it is withheld;
  - no route of section 6.2 computes a figure: the test of the statements of section 8.3;
  - a task linked to a pull request outside its workgroup's assignments answers every filter by `overview`, `situation` and `work_state`, also negated, as without the link;
    the same for boards, backlog, saved filters, counts and automation rules, and once the attention is derived again after an assignment was removed;
  - while the job is stopped after such a removal, the same places answer for the task as for one without an attention record;
  - a milestone with a pull request of a hidden repository has for a member the state and the figures of a milestone without it, and no notification names or counts that pull request;
  - a notification of a milestone is sent only when the recorded transition and the state within the recipient's reach agree;
  - a member with admin rights at GitHub and without reach gets from `GET /v1/orgs/{org}/person-acts` the same bytes as for an unknown repository;
  - the walk over the route table of section 6.2;
  - the tests of the export of section 6.3;
  - an admin maps an owner without a record, and the answer is the same, apart from the ID, when another organization has the owner.
- **Depends on:** RA-05; for links and grants RA-06.
- **For users on the day:** members see only their repositories, and smaller numbers.

### RA-09 Deploy targets at repository level

- **Goal:** a target belongs to the repository, and only a released workgroup rolls out.
- **Modules:** `src/agent_hub/deploy/`, `src/agent_platform/` deploy commands, web `wg-settings` deploy part.
- **Tables:** 2.13.
- **Routes and rights:** R21 to R23, R25; `/v1/orgs/{org}/deploy-attention` by release; creating a target needs an admin in person and names the repository.
- **Migration and backfill:** every active target gets a release for its workgroup with its present sealed body; `repository_id` is named by an admin's client, which can open the body (R25).
  A target without it works as before for its workgroup until RA-10 (section 2.13).
- **Acceptance:**
  - an assignment alone allows no rollout;
  - a new target without a repository is refused, and unnamed ones are listed to the admins;
  - a release needs an assignment of the target's repository;
  - removing the assignment stops the next rollout;
  - the passkeys of ADR-849 are unchanged;
  - after a rotation the copy still opens with the older epoch, rollouts go on, and an admin's client replaces it with the current epoch;
  - a changed target that is interrupted before its last copy leaves the old one working;
  - a member's client cannot write a copy;
  - after the revert of section 10.5 no workgroup whose release was removed rolls out.
- **Depends on:** RA-05.
- **For users on the day:** no rollout changes; a new target is made by an admin.

### RA-10 Clean-up

- **Goal:** what no longer decides is gone.
- **Modules:** `settings.workgroup` in the contract, web, command line and runner; `mergepolicy/constraints.py`; `github_access.Scope` reads records.
- **Tables:** `hub.wg_merge_constraints`, `hub.wg_repository_list`, `hub.repository_cutover_proposal`, `hub.repository_cutover_confirmation`, `hub.repository_cutover_state`, `hub.workgroup_repository_use`, `hub.auto_merge_release` and `hub.installation_reach` are no longer written; they stay readable (E-66) and are not dropped.
- **Routes and rights:** R9 to R11, R26, `merge-constraints` and `repo-watches` with `repo-overview` are removed; the device's second line reads its workgroup's assignments from R20's answer, which it keeps no longer than the operation.
- **Migration and backfill:** the check on `hub.deploy_target` that an active target names its repository (section 2.13).
  The double writes to `hub.pr_link_auto_merge` and `repo` end.
  A `settings.workgroup` event that still holds the retired keys is accepted and the keys are ignored.
- **Acceptance:** no code reads the retired fields; an old event does not fail closed; no rollout passes without an assignment of the target's repository.
- **Depends on:** RA-05 to RA-09, no active deploy target without a repository, and a cutover verified in production by section 10.4 with no defect of it open, because after RA-10 there is no way back.
- **For users on the day:** nothing.

### RA-11 Narrow the wide tokens (added)

- **Goal:** no token of the platform reaches more than the repository it is used for.
- **Modules:** `src/agent_hub/pulls/github_app.py`, `src/agent_hub/personacts/` (`jobs.py`, `rights.py`), `src/agent_runner/ci/github.py`, `src/agent_hub/github_access.py`.
  The job `personacts.rights` reads the collaborators of each coordinated repository with the reader App; each read gets a token for that one repository.
- **Tables, routes, command line, web, migration:** none.
- **Acceptance:** a test over every place that mints requires `repository_ids`; the only exception is the list of repositories, with `metadata: read` on the hub; the use of GitHub's limits is measured, because more tokens are minted.
- **Depends on:** RA-01; it may run beside every package after it.
- **For users on the day:** nothing.

### RA-12 The decision at the source of tokens (added)

- **Goal:** a device can no longer mint, so the hub's decision cannot be passed by a manipulated device.
- **Modules:** `src/agent_runner/central/`, `src/agent_hub/central/`, `src/agent_hub/dfx_app/`; the runner loses the App's key.
- **Tables:** those of ADR-538.
- **Routes, command line, web, migration:** those of ADR-538's packages P4 to P6; this package adds the decision before the token and its test.
- **Acceptance:** no operation gets a token without a row of the decision in the same transaction; no device receives the App's key; the ID of a released name is read with the requester's identity alone (section 7.3).
- **Depends on:** RA-05 and ADR-538 P4 to P6.
- **For users on the day:** nothing.

## 12. Decisions taken in this document

They complete the frame of ADR-3765 and are not the owner's decisions.

1. A read of a not assigned repository first tries public content, whatever the hub knows; only this makes a private and a missing name look the same.
2. A request lasts 14 days, then it lapses with all its holds; a hold has no deadline of its own, and a withdrawal ends the holds too (section 4.5).
3. The uses of a workgroup are recorded before the cutover, because the hub cannot know which repositories a person's own account reaches.
4. The cutover assigns only what an organization admin confirmed in person; RA-05 is released only when every workgroup has a confirmation, of whatever version (sections 10.2 and 10.3).
   It runs workgroup by workgroup in short transactions, and each workgroup is enforced from its own `done` on, so no request waits for the whole cutover.
5. RA-08 is deployed before RA-05.
6. Rules without an order of strictness are chosen by an admin, and the cutover waits for that choice and for every rule that would stop merges.
7. A merge an admin asks for in person needs no assignment.
   A person's own act on GitHub needs the reach alone, as ADR-3765 section 6 decides (section 5.2).
8. A session is judged for its workgroup also on routes of the organization.
9. A write to a repository out of reach answers `404`, not `403`.
10. A dispute about a published list is settled by an admin's publication.
11. A fork the platform writes through is allowed when its parent is assigned and the fork belongs to the acting account; every other fork is a repository of its own.
    The runner reports fork, parent, owner and account after the routing and in the registration (section 4.2).
    A parent the runner learns only from GitHub's answer is decided as a repository of its own, before any access to it.
12. The minting of tokens on devices ends with RA-12, not with RA-05 (section 4.4).
13. A second workgroup gets a deploy target as a copy sealed with its own key, not with the key of the organization, which every member can open.
14. An organization's export holds only the hashes of other organizations' audit rows, and is restored only with the hub-wide file.
15. The decision about one repository reads the live assignment; the prepared reach filters lists and selects stored figures.
16. A request to map a GitHub owner is always accepted as "not confirmed"; only the platform operator learns that another organization has the owner (section 5.7).
17. Only an admin's client seals the copies of a deploy target, also after a change of the target or a rotation of a workgroup key; the hub opens none, and an older epoch stops no rollout (section 2.13).
18. RA-05 closes the reads of the hub's mirror for an operation, RA-06 the other reads of a device (section 6.2).
19. Figures are stored per set of repositories and workgroups, and a figure is withheld while the reader's reach is stale, never shown too high and never computed on request (section 2.17).
    The gain before an admission is a list of stored assignments without a number (section 7.2).
20. A milestone has the state of its reader's reach; the state over all pull requests is recorded, decides when it has ended, and is shown to admins only (section 2.17).
21. The hub's background job reads a released name it has no record of; an admin enters the ID of a repository the hub cannot see (section 7.3).
22. Every operation type that names a repository carries it to the hub, not only the types of GitHub (section 4.2).
23. RA-10 waits until every active deploy target names its repository (section 2.13).
24. Until RA-10 what replaces a key of the workgroup is also written to its old place, so a revert loses no "off" (section 10.5).
    No revert takes back the check of a package or returns to the sealed list.
25. A vault item goes to no host of GitHub by `web.request`; what a session does with a key in its work VM stays the responsibility of the owner who released it (`threat-model.md`, T67).
26. A stored row gets its repository only by an immutable ID of GitHub bound to the row itself or to an immutable object it refers to; neither its name nor number and head of a pull request prove it.
    An ambiguous one grants nothing until an admin names the repository, and what it restricts stays (section 2.14).
27. Rules from unknown constraints stay undecided and block the hub's merges in the repository for every workgroup, until they are published or an admin sets the rules (section 2.10).
28. An assignment an admin removed is an exclusion for the cutover, also one removed before the proposal existed (section 2.9).
29. Which workgroups contribute to the rules of a repository has a version; an assignment during the cutover makes the rules incomplete at once, and no workgroup is `done` on incomplete rules (section 2.10).
