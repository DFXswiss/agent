# PULLS-UNCOUNTED-REPOS – the repositories without a current count, named by the hub

A review of #4408 found that the page "Pull Requests" says how many repositories have no current count and leads to none of them.
The page may not select them itself: it shows what the hub stored (KONZEPT E-101).
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 15.
It extends [PULLS-OVERVIEW-FIGURES](PULLS-OVERVIEW-FIGURES.md); there is no feature switch.

## `GET /v1/orgs/{org}/pulls/open-counts`

- `show=uncounted` is new: `repos` holds only the repositories the figure `uncounted` counts, in the setting's order, each with `open` null.
- They are as many as `uncounted`, which the same stored row holds.
- Every other field of the answer stays that of the whole setting: `total`, `uncounted`, `figures`, `people`, `counted_at` and the four fields of the repositories outside every figure.
- With `limit` the answer holds the first of them and `repos_total` stays the number of all repositories.
- Any other value of `show` is `400 request_invalid` at `/show`.
- Without `show` the answer is the one of before.
- `uncounted_named` (boolean) is new in the answer to `show=uncounted` and only there (follow-up of #5076).
  It is true when the stored state names these repositories, also when there is none.
  It is false while the stored row is one from before the mark: `repos` is empty then and names nothing, whatever `uncounted` says.

A repository that stands after the setting's only for the open pull requests the platform created has no current count either.
It is no part of `uncounted` and none of these repositories.

A repository of `uncounted` is not without any pull request in the figures.
A covered one the hub once read completely, whose read is no longer current, still counts the open pull requests the platform created; its other pull requests wait for the next read.

## Stored state

- The job `coordinator.next_steps` stores with each entry of `hub.core_pull_counted.repos` whether it is one of `uncounted` (the entry's key `uncounted`).
- The request selects the stored entries with that mark and works out nothing.
- Before the organization's row of `hub.core_pull_counted` exists, the entries are those the setting's row stores: `hub.core_pull_overview.unsettled` holds one entry per name, not counted and marked, written by the statement that writes the names (migration `20270101235000_pull_overview_unsettled`, follow-up of #5076).
  The request reads them and marks none itself, also when the first save left the row of the counts out and the pass that held it rolled back.
- An entry of `hub.core_pull_counted.repos` a hub from before stored has no such key, and a hub from before can store such a row again during a deployment.
  The answer then says `uncounted_named` false until the first pass of the job of the present hub.
  The row stores that statement: the column `uncounted_named` is set by a trigger in the statement that writes the entries, whichever hub writes them (migration `20270102094514_pull_counted_named`, follow-up of #5365), and the request selects it.
  That pass changes what the reads answer, so the frame `pulls` follows it and the pages read again.

## Clients

- The web client sends `show=uncounted` from `/o/:org/pulls/repos?show=uncounted`, the address the sentence on the repositories without a current read of the page "Pull Requests" links.
- A hub from before refuses the unknown parameter with `400 request_invalid`, so during a deployment that page says that the read failed; the hub of this change answers it from its start on.
- A client that does not send `show` gets the answer of before.
- The web client shows a sentence of its own for each empty answer: that every repository has a current count (`uncounted_named` true), or that the hub has not named these repositories yet (`uncounted_named` false).
  An answer without `uncounted_named`, of a hub from before the field, does not say whether it names them, and such a hub can answer no row beside an `uncounted` above 0.
  The web client then says only that the hub names no repository and that the answer does not tell whether every repository has a current count (follow-up of #5365).

## Fixtures

- `api/pulls-open-counts.request/valid/uncounted.json`, `invalid/show-of-all.json`.
- `api/pulls-open-counts.response/valid/uncounted.json`, `valid/uncounted-not-named.json`, `invalid/uncounted-named-a-number.json`.
