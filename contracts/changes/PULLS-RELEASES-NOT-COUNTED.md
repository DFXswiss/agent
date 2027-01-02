# PULLS-RELEASES-NOT-COUNTED – a release pull request is never counted as an open pull request

The order of 2027-01-02: a release pull request carries work that was counted when it was open itself, so no count of open pull requests holds it, in any repository, with or without a task.
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 18.
There is no feature switch.

## Which pull requests are releases

The branches decide, never the title: the head is a branch of the release flow and the base a later one.

| Head | Base |
|---|---|
| `develop` | `staging`, `main` or `master` |
| `staging` | `main` or `master` |

A merge back from `staging` into `develop`, and one from `develop` into a work branch, are none and count.

Limit: the rule does not read whether the repository has `staging`, because the hub stores no such fact for every repository.
So `develop` straight into `main` or `master` is a release in every repository, also in one with `staging`.

## `GET /v1/orgs/{org}/pulls/open-counts`

- `total`, `open` of each repository, `people`, `figures.all` and `figures.feature` hold no release pull request.
- `figures.all` and `figures.feature` are equal from now on; both stay, so the form of the answer is unchanged.
- `figures.release` holds the release pull requests, and they are in no other figure.
- `next.release` of `figures.all` and `figures.feature` is always 0, because only a release pull request has that actor; the key stays.

## `GET /v1/orgs/{org}/pulls/open-list`

`open` and `pulls` hold no release pull request, so `release` of a row is always false.

## `GET /v1/orgs/{org}/pulls/open-all`

- `kind=feature` and `kind=all` answer every open pull request that is no release, with the total of `open-counts`.
- `kind=release` answers the release pull requests, with the total `figures.release`.
- `release` of a row and the filter `kind` mean the releases of the table above.
- `next` of a merge back is who has its work, never `release`; its `blockers` still name `release`, because the hub does not merge it by itself.

## `GET /v1/orgs/{org}/pulls/open-history`

- With `form=3` no point counts a release pull request, also none of the past: the hub counts every point anew from the times of the pull requests.
- With `form=2`, and without `form` and person, the answer holds the former snapshots.
  A snapshot taken by a hub with this change counts no release pull request.
  The ones before count them and stay, because a snapshot holds only how many pull requests were open and not which.
  Only a page opened before 2026-12-31 asks for them, so the answer gets no field that says since when.

## `GET /v1/workgroups/{wg}/pr-links`

- The lists `state=open` and `state=unknown` without `task`, `counts`, `stale_people`, `open_people` and `total` hold no link of a release pull request.
  `agent-platform pr list --by-person` prints `stale_people` and `counts.stale`, so it counts none either.
- The list of a task, the list of every link and the read of one link hold it as before, with its state.
- The hub knows the branches from its own row of the pull request (`hub.core_pull` or `hub.covered_pull`).
  A link whose pull request it knows from the read of its name alone counts, because that read holds no branches.

## Older clients and hubs

No field is added, removed or given another type, so a page opened before the deployment reads every answer.
During a deployment the hub that ran a pass last decides the figures; once the former one is gone, the next pass stores them by this rule.
