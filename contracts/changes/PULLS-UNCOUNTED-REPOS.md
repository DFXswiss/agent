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

A repository that stands after the setting's only for the open pull requests the platform created has no current count either.
It is no part of `uncounted` and none of these repositories.

## Stored state

- The job `coordinator.next_steps` stores with each entry of `hub.core_pull_counted.repos` whether it is one of `uncounted` (the entry's key `uncounted`).
- The request selects the stored entries with that mark and works out nothing.
- No table and no column is new, and no migration changes a stored row.
- An entry a hub from before stored has no such key, so the answer names none of it until the first pass of the job after the deployment.
  That pass changes what the reads answer, so the frame `pulls` follows it and the pages read again.

## Clients

- The web client sends `show=uncounted` from `/o/:org/pulls/repos?show=uncounted`, the address the sentence on the repositories without a current read of the page "Pull Requests" links.
- A hub from before refuses the unknown parameter with `400 request_invalid`, so during a deployment that page says that the read failed; the hub of this change answers it from its start on.
- A client that does not send `show` gets the answer of before.
