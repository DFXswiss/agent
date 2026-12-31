# PULLS-OVERVIEW-FIGURES – the open pull requests answer stored facts and figures only

The owner's order of 2026-12-29: the page "Pull Requests" is a correct overview, every figure is a link to a list that shows exactly the rows it counts, and state, blockers and next actor never contradict each other.
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 13 and [ADR-3368](../../docs/platform/adr/3368-every-open-pull-request-shows-its-next-step.md).
It carries out KONZEPT E-101 for the four reads below: the hub works every value out in the background and stores it, and a request selects and sorts stored rows.

There is no new feature switch; `pulls_one_page` and `pulls_age_filter` stay as they are.

## Words

- Age class: the largest bound a pull request is open for longer than, `24h`, `3d` or `7d`; null within the first 24 hours.
  The filter `age=24h` holds the classes `24h`, `3d` and `7d`.
- Kind: `feature`, `release` (the head branch is `develop` or `staging`) or `all` (both).
- Scope: the whole setting of the organization; a workgroup (`wg`: the responsible task lies in it); a workgroup and a person (`wg` and `person`: that task's responsible person).
- Current count: a repository gets one once its read is current and the hub worked out every open pull request of it in one pass.
  It keeps it while its read is current and the last such pass is at most 10 minutes back.
  After it lost the count, it gets one again only in the first way.
- Counted: open, of a repository of the setting with a current count.
  A row a list shows and a pull request a figure counts are the same stored fact, written in one transaction.

## Queries

| Query | Reads | Values |
|---|---|---|
| `wg` (new) | all four | a workgroup ID the caller reads; any other is `404 not_found` |
| `person` | all four | as before; now always within one workgroup |
| `kind` | `open-all` | `feature` (default), `release`, new `all` |
| `state` | `open-all` | the states below, and the former `review`: `review_defects` and `review_missing` together |
| `next` (new) | `open-all` | the next actors below |
| `form` (new) | all four | `2`: the present form; without it the former words or a refusal ("Clients from before") |

- `person` without `wg` means the default workgroup of the organization, as the page's address does; a caller who does not read it gets `404 not_found`.
- `person` needs `form=2` on each of the four, `person=none` of `open-all` alone does not; without it the answer is `409 client_outdated`.
- `person=none` (`open-all`) is not combined with `wg`: `400 request_invalid` at `/person`.
- `person=mine` (`open-history`) stays.

## `GET /v1/orgs/{org}/pulls/open-all`

- `pulls[].state`: `draft`, `conflict`, `red`, `review_defects`, `review_missing`, `waiting`, `ready`, in this order of precedence, which is also the order of `sort=state`.
  They replace `review`: `review_defects` says that Review 1 or Review 2 found defects at the head, `review_missing` that none did and one is missing.
  A superseded pull request, a release one as well, is never `ready`: with everything else done it is `waiting` with the blocker `superseded`.
- `pulls[].blockers`: the same words as before, now stored.
- `pulls[].next`: `session`, `person`, `author`, `merge`, `ci`, `hub` or `release`; the hub derives it together with `state` and `work`, so the three cannot contradict each other.
  - `session` (new): the responsible task has the work, for example a missing review, defects, red checks or a conflict.
  - `person`: only a person can go on: the owner's merge, a finished pull request that waits for a person, or a head in a fork whose light checks still have no run when the hub's wait for them ends (`person_merge`, [ADR-1417](../../docs/platform/adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum on forks).
  - `author`: no task is responsible, so the author has it.
  - `merge`: its merge is due, queued or runs, or it is ready and nobody has a step.
  - `ci`: `work` waits for the checks or for GitHub's merge state; also of a pull request without a task, where `work` was `idle` before.
  - `hub` (new): the hub has the step itself, for example the auto-fix of a conflict or its next look at a new head.
  - `release`: an agent merges it into `staging`, a person into `main`.
  - It is the same for every reader, also where `work` is `hidden`, and names no session, task, person or workgroup.
- `pulls[].work` for a caller who does not read its workgroups: the owner's merge is shown only while no merge request for it is live, else `hidden`.
- `pulls[].age` (new): `24h`, `3d`, `7d` or null, the age class.
- `total`: integer or null.
  It is the stored figure with exactly the filters of the request, and null where none is stored: with more than one of `state`, `next`, `repo` and `person=none`, with `age=month`, with a `repo` that has no current count, and while no repository of the setting has one, as before the first pass ended.
  `state=review` has a stored figure of its own.
  A page without a total goes on by `more` and `next`.
- `uncounted`: integer, stored; before the first pass ended, the number of repositories of the setting.
- `counted_at` (new): time or null, when the hub last checked the figures against its rows after it worked out every pull request of the organization; null until it did.
  While the job that stores the answers itself stands still, nothing else changes: the stored values stay and this time says how old they are.
- A repository that had no current count gets one only once the hub worked out every open pull request of it; until then it stays one of `uncounted`.
  A new pull request of a counted repository joins the list, the figures and `counted_at` with its first row, some seconds later, and a reopened one once the hub worked it out again.
  One the hub cannot work out again keeps its last row, and `counted_at` stands still; after 10 minutes its repository has no current count and is one of `uncounted` until the hub works out all of it.

A total is stored for each scope, each age (none, `24h`, `3d`, `7d`; `day` and `week` read those of `24h` and `7d`) and each kind, alone or with one of `state`, `next`, `repo` and `person=none`.

## `GET /v1/orgs/{org}/pulls/open-counts`

- `repos[].open`, `total`, `uncounted`, `repos_total`: as before, now stored; `total` counts both kinds.
- `figures` (new): null exactly while `total` is null, else `{all, feature, release}`, each of them:
  - `open`: integer.
  - `states`: an object with every state above as a key and an integer.
  - `next`: an object with every next actor above as a key and an integer.
  - `no_task`: integer, the ones without a responsible task (0 within a workgroup).
- `counted_at` (new): as above.

Each figure is the `total` of `open-all` with the same scope, age and kind and that one filter.

## `GET /v1/orgs/{org}/pulls/open-list`

- `open`: the stored figure of the repository, null while it has no current count; the rows are the stored counted ones.
- `counted_at` (new): as above.

## `GET /v1/orgs/{org}/pulls/open-history`

- `counts` (new): `{wg, person, age}`, each null or the value the points count: what the chart's title says.
- `slots` (new): integer, the time slots of the window, the length of `points`.
- `complete` (new): integer, the slots with a count.
- `gaps` (new): integer, the slots without one.
- `absent` (new): integer, those of the gaps that are older than the figures by age; 0 without an age.
- `stale` (new): boolean, the newest snapshot is older than two slots.
  Only the job `pulls.open_history` writes it, so while that job itself stands still the last value stays; `latest_at` is the time of the newest snapshot in any case.
- A snapshot counts the open pull requests of the setting, their persons and their ages at the moment the job takes it, not the stored figures.
  It is complete only while the read of every repository of the setting is current then; the hub tries again within the slot and else keeps it as partial.
- `points` end at the newest slot the hub settled, so a slot whose snapshot is still to come is no gap; a slot without one counts as a gap from 60 seconds after its end on.
- For up to about a minute after the deploy the job has settled no window yet: `points` is empty and `first_at` null, as without a snapshot.
- `person`, `age`, `age_since`, `first_at`, `latest_at` stay.

## Clients from before

A page that was open during the deployment keeps its client until it is loaded again, and that client refuses the whole list for one word it does not know.
It sends no `form`, so `open-all` answers it in its own words, and the other three reads as before with new fields:

- `state` is `review` for `review_defects` and `review_missing`.
- `next` is `person` for `session` and `hub`, or `author` where the caller sees no responsible person.
- `total` is always a number, the stored one; it is 0 while no repository, or not the one asked for, has a current count, as before.
  No request counts: filters without a stored total (more than one of `state`, `repo` and `person=none`, or `age=month`) are `409 client_outdated`.
- What only the present form knows is `409 client_outdated` without `form` as well: `next`, `wg`, `kind=all`, `state=review_defects` and `state=review_missing`.
- That page then shows the failed read with the hub's text, which asks to load the page again; its other lists go on.
- A chosen person is `409 client_outdated` without `form` in all four reads, also `person=mine` of `open-history`.
  That client means the sum over the workgroups the caller reads, which the hub does not store, and other figures under the same filter would be wrong without a sign of it.
  `person=none` is answered as before.

`age` and `counted_at` are in both answers; that client ignores them.
A hub from before answers `form` with `400 request_invalid` without a pointer.
The web client then asks once more without `form`, and reads that hub's `review` as it is, but only where that hub means the same pull requests by the query.
It does not for a chosen person, whom that hub sums over the workgroups the caller reads, nor for `review_defects` or `review_missing`, which it does not know apart.
Those reads fail like any answer in another form, and the page says that they are not available.
The other three reads do the same for a chosen person: that hub refuses their `form`, and their `wg`.
They also check the answer for `counted_at` (`open-counts`, `open-list`) or `counts` (`open-history`).

## Clients

- The web client of this change sends `form=2` and reads the new states and actors and a null `total`; it shows no new figure.
- A kept address with the former state `review` shows both states of a review; the filter offers it only while the address names it.
- With a chosen person it sends `form=2` in the other three reads as well.
- Any other caller of `open-all` sends `form=2` for the states, actors and totals above.
- With a chosen person it sends `wg`, the workgroup of the page's address, in all four reads, and its links to the lists carry it; an address without `wg` means the default workgroup, in the client as in the hub, and is sent without it.
- The page itself is rebuilt on these fields by pull requests of its own.
