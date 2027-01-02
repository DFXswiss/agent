# ADR-1035: The central repository overview

Status: Accepted (2026-12-12); amended by [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) (2026-12-14)
The device reader of sections 2 to 4 is removed from the code (2026-12-15).
Amended by [ADR-4679](4679-the-hub-names-a-red-branch-with-its-cause.md) (2026-12-31): `blocked` follows the hub's verdict on the branch, and a red branch holds no merge.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the overview and a person's ignored pull requests show and take only repositories the reader reaches: those assigned to one of their workgroups, and every one for an admin; the watched repositories (`hub.repo_watch`) and their overview route end.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-70](../KONZEPT.md#e-70), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: An organization keeps a list of watched repositories at the hub.
  The central executor keeps the state of every listed repository current - one GraphQL read per changed pull request on GitHub's webhook events, a full read of each repository as the bounded fallback - and reports it to the hub: per open pull request its class and states in the clear beside an opaque tag, its number, title, author and branches sealed under the workgroup key.
  The hub counts, totals and keeps every change append-only; `GET /v1/orgs/{org}/repo-overview` answers the page `/o/:org/repos` (live without reload) and `agent-platform repo overview` in one read without a GitHub token on the client.
  Behind the feature switch `repo_overview` (`src/agent_hub/features.json`).

(Numbered after its pull request, `adr/README.md`.)

Amended 2026-12-14 (owner decision of that day, pull request #1137): the hub itself reads the pull requests of the core repositories of `docs/a38.md` with a read-only GitHub App and keeps their state in the clear.
Sections 1 to 5, 9 and 10 of this ADR are retired by ADR-1137 (`agent-platform repo watch add` and the watched list are gone; the owner's steps are those of the runbook `hub-operation.md` section 2.1).
Of sections 6 to 8, ADR-1137 section 9 names each part; in short:

- Stays: the counting rule, the classes `release`, `superseded`, `draft`, `conflict`, `red` and `waiting`, the counts and `blocked`; the page `/o/:org/repos` with its table, total row, summary figures, list and filters; the CLI `agent-platform repo overview` and its options.
- Replaced:
  - the classes decided by the executor → computed by the hub at write time (ADR-1137 section 5);
  - class 6 `ready`, its count and the filter value `ready` → `merge_ready` (ADR-1137 section 5);
  - the task join over `pr_link` tags → the clear join of ADR-1137 section 6;
  - the address `:watch` → `/o/:org/repos/:owner/:name`;
  - the frame `repo_overview` per workgroup → the frame `pulls` `{org_id}`;
  - `GET /v1/orgs/{org}/repo-overview` with `watch=`, the watched list and the opening with workgroup keys → the clear routes per organization of ADR-1137 section 7.
- Retired: `/o/:org/repos/manage`.

Removed 2026-12-15: the device reader of sections 2 to 4 is gone from the code, as ADR-1137 section 9 retired it.
`agent_runner/github/overview.py` and its daemon task, the routes `GET /v1/device/repo-overview` and `POST /v1/device/repo-overview/{watch}`, the device hint `repo_overview` and the runner's feature `central.repo_overview` no longer exist.
The tables of section 4 keep their rows (E-66) and are no longer written; the read action `read.device.repo_overview` stays for the audit rows already stored.
Sections 2 to 4 below describe that reader as it was.

## Context

The owner, 2026-12-12: the orchestrator session must know, at any time, the complete state of a fixed list of
repositories, and no client may ask GitHub per repository - it has to be central, in the hub.
Measured the same day:
the orchestrator asked GitHub one GraphQL query per repository per pass (8 repositories, about 280 open pull requests,
10 to 60 seconds per pass); `agent-platform pr list --org` took 7 minutes and answered 2607 links (1.9 MB), and only
for pull requests linked to tasks.

The hub cannot read GitHub (it holds no credential, rule [E-62](../KONZEPT.md#e-62)) and stores no repository, commit, pull request number or
text in the clear (04-crypto.md section 7; ADR-608 for links, ADR-798 A1.3a for webhook deliveries).
Changed by rule E-83 (2026-12-14) for the core repositories: the hub reads their pull requests itself and keeps them in the clear (ADR-1137).
Changed by decision D-2 of ADR-1316 (2026-12-22) for linked pull requests: a named link keeps its repository and number in the clear (`hub.pr_link_pull`).
The central
executor holds the credentials, the workgroup keys of the organizations it serves and the platform key the webhook
deliveries are sealed for (ADR-538, ADR-798 addendum 1).
A device decides nothing (rule [E-76](../KONZEPT.md#e-76)): what it reads, when and
for whom comes from the hub.

The counting rule of the owner (2026-12-12): "open pull requests" are the pull requests from a feature branch into
`develop`, in a repository without `develop` into the default branch.
Release pull requests (head branch `develop` or
`staging`) are not counted and not listed; only an explicit filter shows them.

## Decision

### 1. The watched list

A watched repository (`hub.repo_watch`) belongs to an organization and one of its workgroups (the default workgroup
unless the admin names another): its name `<owner>/<name>` is sealed under that workgroup's key (`sealed`, section 5)
with the epoch; the hub keeps the ID, organization, workgroup, epoch, who added it and when, and who removed it and
when.
Removing an entry sets `removed_at` (the row and everything read for it stay, a choice of this design and not a demand of [E-66](../KONZEPT.md#e-66)).

- Readable for every reader of the workgroup (every member reads the default workgroup; every org admin reads every
  workgroup, ADR-058).
  A private repository is therefore listed in a workgroup whose readers may see it: the existing
  rule of who reads a workgroup decides who sees the repository, its pull requests and its counts.
- Written by an org admin only: `POST /v1/orgs/{org}/repo-watches {wg_id, epoch, sealed}` (at most `WATCH_MAX` = 50
  active per organization), `POST /v1/orgs/{org}/repo-watches/{id}/remove`; audit `repo_watch.add`, `repo_watch.remove`.
  The web page (section 7) and the CLI (`agent-platform repo watch add|remove|list`) seal and open the name; the client
  refuses a name the organization already lists (it opens the list first; the hub cannot compare sealed names).
- The seed of the organization DFX - the eight repositories of the owner's order - is added by an org admin with the CLI
  after the release (section 10); it is no migration, because a migration would have to carry the names in the clear.

### 2. Who reads GitHub: the central executor, assigned by the hub

`GET /v1/device/repo-overview` answers a platform device the watched entries it serves: every active entry of every
organization whose **reader** it is - the online valid central executor with the smallest ID that announced the feature
`central.repo_overview` and is an active member of the organization (the rule of `central.store.candidates`).
Each
entry carries its workgroup and epoch, the sealed name, who added it, and the open pull requests the hub holds for it
(tag, epoch, sealed body), so the executor knows which ones it must find merged or closed.
The answer also carries the
timing the executor follows (`refresh_s`, `live_refresh_s`, `min_interval_s`): the device keeps no schedule of its own.
An answer without that timing is refused by the device (`decision_missing`, it reads nothing); before its first valid
answer it waits for the hint `repo_overview`, which the hub sends after a change of the list and on every connection of
a platform device that announced the feature; a read of the assignment that fails for a transient cause (the hub
unreachable, `429`, `5xx`) is asked again on the sync protocol's backoff (03-api.md section 6.2, 1 s doubling to 30 s)
or after the hub's `Retry-After`, a refusal waits for the next hint.
An entry the executor cannot open is reported with the error `keys_missing`.
The
hub refuses an entry or a report under an epoch the workgroup does not have (`400 params_invalid`, as the link route of
ADR-608), and a version of a pull request is new also when only its link tags changed (a key rotation).
Every other device gets an empty list; a device of an organization `403` (as the webhook feed).

The executor reads with the GitHub identity of the entry's workgroup, acting for the admin who added the entry while
that admin still writes in the workgroup (as the conflict watch reads for the task owner, ADR-636, and the branch keeper did until ADR-1316 P9a): the workgroup's
default identity, else the organization's, else the admin's own primary record.
Its token is scoped to the repository
with read permissions only (`github.read_overview`: pull requests, contents, issues, checks, statuses; ADR-681).
An
entry it cannot read (no identity, the admin left, GitHub refuses) is reported with the error code instead of a state,
and the page and the CLI show it.

### 3. Freshness: webhooks first, a bounded reconciliation poll as the fallback

- **Events** (used where GitHub's webhooks are live for the repository's owner, ADR-798 A1.3): the executor reads the
  feed `GET /v1/device/github-events` on every hint, opens the sealed fields with the platform key and matches the
  repository against its entries.
  A `pull_request`, `pull_request_review`, `issue_comment` of a pull request, or a
  check event that names a pull request number re-reads that one pull request (one GraphQL query, about 1 point); a
  check or status event that names only a head commit re-reads the pull request whose head it is (the executor knows
  the heads of its last read) or, for the head of `develop`, `staging` or `main`, the three branch states; a `push` to
  one of these branches re-reads the branch states; an `issues` event re-reads the count of open issues.
  Bursts are
  coalesced: per pull request at most one read per `min_interval_s` (5 s), the newest event wins.
- **Reconciliation poll**: every entry is read completely (all open pull requests, paginated by 100, issues and branch
  states) every `refresh_s` (60 s) while no webhook of its owner is live, and every `live_refresh_s` (300 s) while one
  is - the bound for a delivery that never came.
  A full read also learns the end of every pull request the hub still
  holds open but GitHub no longer lists (`merged` or `closed`, one batched query).
- **How stale the data can get**: with live webhooks a change on GitHub is visible within about 10 seconds (delivery
  lag of 1-3 s, the feed hint, one read of 1-2 s, the report, the live frame to the browser); a lost delivery is
  corrected by the next full read, at most `live_refresh_s` (5 minutes) later.
  Without webhooks a change is visible at
  most `refresh_s` plus one full read later (about 60-70 seconds).
  Every answer carries `read_at` per repository, so a
  reader always sees how old the data is.
  `issues` is added to the events of `deliveries.EVENTS` (the owner's
  checklist, section 10).

### 4. What the executor reports and what the hub keeps

`POST /v1/device/repo-overview/{watch}` (the entry's reader only; at most 500 pull requests per report, a larger read
is sent as several reports, the snapshot with the first) with what one read found: the repository's state
(`private`, `open_issues`, the CI state of the heads of `develop`, `staging` and `main`: `success`, `failure`,
`pending` or `none` for a branch without a head or checks, null for a branch that does not exist), the pull requests it
read and the time of the read, or the error code of a read that failed.
Per pull request:

- In the clear: `tag` (HMAC of repository and number, section 5), `state` (`open`, `merged`, `closed`), `class` (section 6), `draft`, `release`, `counted`, `ci` (`success`, `failure`, `pending`, `none`), `mergeable` (`clean`, `conflict`, `unknown`), `review` (`approved`, `changes_requested`, `review_required`, `none`),
  the link tags of the pull request under the workgroup's epochs (ADR-608's `pr_link` tags) and `fp`, an HMAC of the sealed content
  - Sealed (section 5): number, title, author, head and base branch, GitHub's `updated_at`

The hub keeps (migration `repo_overview`):

- `hub.repo_item`: one row per version of a pull request, written only when something changed (a clear field or `fp`);
  the previous version is marked `superseded_at` and stays (rule [E-66](../KONZEPT.md#e-66)).
  The current rows are those without
  `superseded_at`; a pull request that ended keeps its last row with `state` `merged` or `closed`.
- `hub.repo_snapshot`: the repository's state, one row per change, the previous one marked `superseded_at`.
- `hub.repo_change`: append-only, one row per change the hub sees when it writes a version: `opened`, `merged`,
  `closed`, `class` (from, to), `branch` (branch, from, to).
  It is the answer of `--since`.
- `hub.repo_watch.read_at`, `read_error`, `read_by`: the time, the error and the device of the newest report (metadata
  updated in place, as `pr_link_watch.polled_at`).

### 5. Sealing

All keys derive from the workgroup key `WK_e` of the entry's workgroup (04-crypto.md section 4.11c):

- `k_rw = HKDF(WK_e, info=P‖"repo-watch")`: AES-256-GCM of the watched name, `canonical({"repo": "<owner>/<name>"})`
  padded to 160 bytes, AAD `P‖"repo-watch\0"‖org‖"\0"‖wg‖"\0"‖epoch‖"\0"‖watch_id`.
- `k_rp = HKDF(WK_e, info=P‖"repo-pull")`: AES-256-GCM of a pull request's body (the sealed column above, body JSON,
  padded to a multiple of 256 bytes, the title cut to 300 characters), AAD
  `P‖"repo-pull\0"‖watch_id‖"\0"‖epoch‖"\0"‖tag`.
- `k_rt = HKDF(WK_e, info=P‖"repo-pull-tag")`: the tag, `b64u(HMAC(k_rt, canonical({"number": n, "repo": repo})))`
  with the repository in lower case.
- `k_rf = HKDF(WK_e, info=P‖"repo-pull-fp")`: `fp = b64u(HMAC(k_rf, body))` over the unpadded body: equal content gives
  equal `fp`, so the hub writes no version for an unchanged pull request without reading it.

The executor seals a pull request under the epoch of its entry (the epoch the name was sealed with), so the tag of a
pull request stays the same for the entry's life and a rotation of the workgroup key never makes the hub take it for a
new one; the link tags are computed under every epoch of the workgroup it holds.
Readers open with the epoch the row
names.
The hub sees in the clear only what section 4's left column names (04-crypto.md section 7, new row).

### 6. Classes and counts: decided by the executor from GitHub's facts, counted by the hub

The class of an open pull request, the first that applies:

1. `release`: the head branch is `develop` or `staging` (whatever the title says);
2. `superseded`: a label or the title contains "supersed" (case-insensitive);
3. `draft`;
4. `conflict`: GitHub reports `mergeable` `CONFLICTING`;
5. `red`: the CI rollup of the head is `FAILURE` or `ERROR`;
6. `merge_ready`: open and not a draft, `mergeable` clean for the current head and base, CI `success` on the head, and Review 1 and Review 2 naming the current head without defects (the one-review waiver of `.github/pr-guard.json` counted here until #2451, which takes the review rule of every merge, ADR-1153).
   Amended 2026-12-14 by [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 5 (the owner's rule): it replaces `ready` (CI `SUCCESS` or no checks, mergeable, review not `CHANGES_REQUESTED`);
   A pull request the hub's stored merge decision holds is shown and counted as `waiting`, with the condition that holds it ([ADR-1869](1869-e93-agent-db-authority-implementation.md) section 7);
7. `waiting`: everything else (CI running, mergeable unknown, a review missing or with defects).

The count `ready` of this section is the count `merge_ready` since that amendment; GitHub's `reviewDecision` decides no class.

`counted` is true for a pull request that is no release pull request and whose base is `develop`, or the default
branch in a repository without `develop` (the owner's counting rule).
The hub counts per repository and in total over
the repositories the reader reads: `open` (counted), `draft`, `conflict`, `red`, `ready`, `superseded`, each among the
counted ones, and `open_issues`; release pull requests are never counted and are listed only with `release=1`.
A
red CI on `develop` or `staging` is answered as `blocked: true` on the repository (it blocks every merge there).
The
client computes none of these figures ([E-58](../KONZEPT.md#e-58), CONTRIBUTING "The frontend shows what the database
holds").

A pull request's task: the hub joins its link tags with `hub.pr_link` of the entry's workgroup and answers the task,
its number and state, and `living` - the task is not closed and its newest main session has not ended (`failed`,
`stopped`).
The clients filter by it - "without living task" on the page, `--no-task` in the CLI - from the hub's
answer; the route has no such parameter.

### 7. The page

`/o/:org/repos` (category "Tasks", after "Pull requests"; hidden while the feature is off) follows the calm pages
(ADR-796) and the 100 ms goal: one read of the overview without the pull requests, a table with one row per watched
repository - open, drafts, conflicts, red CI, ready to merge, open issues, CI of develop, staging and main, the age of
the read - and the total row; a repository whose `develop` or `staging` is red is marked at the top of the page.
A row
opens `/o/:org/repos/:watch`, the repository's pull requests with the fields of section 4 and the filters author,
class (ready, draft, conflict, red CI, superseded, release) and "without living task"; every pull request links to
GitHub and every task to its page.
The pages reload on the live frame `repo_overview` (`{org_id, wg_id}`, sent to the
readers of the workgroup after every report that changed something), without a reload of the browser.
The page opens
with two summary figures no column shows (the repositories blocked by a red `develop` or `staging`, the superseded
pull requests, both counted by the hub); the total row is the one place of the column totals, no figure repeats them.
An org admin manages the list at
`/o/:org/repos/manage` (a full-list sub-page with each entry's workgroup and the age or error of its newest read; a
new entry under the workgroup the admin chooses, a removal only after a confirmation).

### 8. The read: one call for sessions and the orchestrator

`GET /v1/orgs/{org}/repo-overview` (right: member of the organization; rows only of workgroups the caller reads):

- without parameters: every repository with its counts, states, `read_at`, `read_error`, and the totals;
- `watch=<id>` one repository; `pulls=1` with its current pull requests (the release ones instead with `release=1`), each
  with its task;
- `since=<time>` the changes after that time (at most 1000, oldest first by time and ID, `more` when there are
  further ones; the next page names the time and ID of the last change it got, `since` and `after`, as one report
  writes many changes with one time), each with the sealed body of the version of its pull request it was seen on.

`agent-platform repo overview --org <org_id>` makes this one read (with `--since`: the watched list, then the hub's
pages of changes, at most 20 reads of 1000 changes each), opens the names and bodies
with the user's workgroup keys and prints JSON: `--repo <owner/name>` (repeatable), `--summary` (one line per
repository, no pull requests), `--fields a,b,...` (the fields of each pull request), `--class`, `--author`,
`--no-task`, `--release`, `--since <ISO time>` (what was opened, merged, closed or changed its class).
It needs no
GitHub token and answers within one second for the eight repositories (the hub's read is indexed; the opening is local).

### 9. The feature switch

`repo_overview` in `src/agent_hub/features.json`, one line per environment.
While it is off the routes
of sections 1, 2, 4 and 8 do not exist (`404`), the page and its navigation entry are not shown, the CLI says so, and
the executor's job asks nothing (its assignment answers `404`).
Switching it on in production is the one-line change of
that file in its own pull request.

### 10. The owner's checklist after the switch is on

1. An org admin seeds the list with the eight repositories of the owner's order: `agent-platform repo watch add --org
   <DFX org id> <owner/name>...` (a private one under a workgroup whose readers may see it, `--wg`).
2. GitHub organization DFXswiss → Settings → Webhooks → the platform's hook: add the event "Issues" (ADR-798 A1.7
   lists the others).
3. The identity of the workgroup must read every listed repository (the DFX GitHub App installed on them, or the
   admin's account a collaborator of the private ones); an entry it cannot read shows its error.

## Amendment 1: a personal ignore list (2026-12-14)

The owner, 2026-12-14: a person leaves pull requests they chose to ignore out of their own repository overview, in the agent tool and on the web, and later out of their own notices.
[ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) ("Coordination with open pull requests") re-keys the list from the tags the client computed and sealed onto the hub's own row of the pull request, `hub.core_pull`, and lets the hub filter the ignored ones out of the reader's answer; this amendment is written as re-keyed.

- `hub.core_pull_ignore` (migration `20261214222314_core_pull_ignore`) keeps one row per person and pull request of a core repository, on its row of `hub.core_pull`.
- Removing a row sets `removed_at` (a choice of this design, not a demand of [E-66](../KONZEPT.md#e-66)); ignoring the pull request again adds a new row.
- `GET /v1/orgs/{org}/pulls/ignores`, `POST /v1/orgs/{org}/pulls/ignores {repo, number}` (`owner/name` or the alias) and `POST /v1/orgs/{org}/pulls/ignores/{id}/remove` are open to every member of the organization, each only for their own rows (at most 500 active rows per person and organization).
  A row of a repository no longer listed is kept and counted, and listed again once the repository is.
- They are audited as `pull_ignore.add` and `pull_ignore.remove`; the list is the read `read.org.pull_ignores`.
- The reads of ADR-1137 section 7 are the caller's: `GET /v1/orgs/{org}/pulls/summary` leaves the caller's ignored open pull requests out of the counts and totals and names per repository and in total how many it left out (`ignored`); the counts are thereby per person, and the hub still counts them (rule [E-58](../KONZEPT.md#e-58)).
  Since 2027-01-01 it counts them before the request ([E-101](../KONZEPT.md#e-101)): a person who ignores a pull request has stored counts of their own (`hub.core_pull_count`), and a change of the ignore list is counted at once.
  Such a change sends the frame `pulls` to that person alone, since nobody else reads those counts: what one person ignores makes no page of another one read again.
- `GET /v1/orgs/{org}/pulls` and `GET /v1/orgs/{org}/pulls/changes` leave them out with `ignored=0`, the default, and list only them with `ignored=1` (the list: release or not, unless `release` or `class` says otherwise), in the statement itself, so a page, `more` and `next` count only what the caller gets.
- `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` answers an ignored pull request as well; every pull request says whether the caller ignores it (`ignored`).
- `agent-platform repo ignore add|remove|list --org <org> <owner/name>#<n>` names a pull request by its repository and number.
- The page `/o/:org/repos` offers "Ignore", "Unignore" and "Show ignored" once it reads the routes of ADR-1137 section 7; until then the agent tool is the only client (`agent-parity.md`, action `pull-ignores`).
- The overview sends no notices today, so there is no notice to filter yet; notices of the core pull requests leave a person's ignored ones out from their first version.

## Rejected alternatives

- **The hub reads GitHub itself**: the hub holds no credential (rule [E-62](../KONZEPT.md#e-62)) and must not see repositories in the clear.
  Chosen after all by the owner's decision of 2026-12-14 (rule E-83, [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)) for the core repositories.
- **One sealed snapshot per repository**: the hub could not count, total or filter (the client would compute figures,
  E-58), and every change would store the whole repository again (some 30 KB each, several hundred times a day per
  busy repository, kept forever by E-66).
  Per pull request a version is about 600 bytes.
- **Counts sealed by the executor**: a total across workgroups would tell the readers of one workgroup the figures of
  another; the hub counts only the rows the reader may read.
- **Everything in the clear**: refused by 04-crypto.md section 7 (titles, authors, branch names and repository names
  stay sealed).
  The clear fields are states like the merge state of ADR-608's watch, bound to an opaque tag.
- **A full read on every event**: a CI run of 60 jobs sends dozens of deliveries; a full read of a repository with 100
  pull requests costs several GraphQL points, the per-pull-request read about one.
- **The seed as a migration**: it would put repository names - one of them private - in the clear into this public
  repository and the hub's database.

## Consequences

- A session and the orchestrator read the state of every watched repository in one call within a second, without a
  GitHub token; the web page updates within seconds of a change on GitHub while webhooks are live.
- The central executor spends its GraphQL budget mainly on single pull requests; the fallback costs about 8 x 3 points
  per minute without webhooks, a fifth of it with them.
- The hub keeps three more append-only tables of small rows; their size shows in `agent_hub_table_bytes`.
- Links of a pull request in another workgroup than the entry's are not found (the executor computes the tags of the
  entry's workgroup only).
