# PULLS-PERSON-BARS – the open pull requests per responsible person, one filter for the whole page

The owner's order of 2026-12-31: the page "Pull Requests" shows a bar per responsible person, the bars add up to the one total of the set filter, and no part of the page shows a figure of another filter.
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 16.
It extends [PULLS-OVERVIEW-FIGURES](PULLS-OVERVIEW-FIGURES.md); there is no feature switch.

## Queries

`form=3` is new in `GET /v1/orgs/{org}/pulls/open-counts`, `open-list` and `open-all`.
It asks for the answer of `form=2`, in which `person` has another meaning:

| `person` without `wg` | Holds the open pull requests |
|---|---|
| a user ID | whose responsible person that is, in every workgroup the caller reads |
| `none` | without a responsible task, so without a responsible person |
| `hidden` | whose responsible task lies in a workgroup the caller does not read |

- Every counted pull request belongs to exactly one of these for each caller, so together they are the whole setting.
- `person` with `wg` is that person in that workgroup, as with `form=2`; `none` and `hidden` with `wg` are `400 request_invalid` at `/person`.
- `hidden` says how many such pull requests there are and lists them with `task_hidden`, as the list without a filter does; it names no person, task or workgroup.
- `form=2` is answered as before: a person without `wg` is that person in the default workgroup, and `none` is known to `open-all` alone.
- `open-history` answers `form=3` since [PULLS-COURSE](PULLS-COURSE.md), in a form of its own; the points of its `form=2` are stored per person and workgroup.

## `GET /v1/orgs/{org}/pulls/open-counts`

- `people` (new): the bars of the page, `[{person, open}]`, the largest first; `person` is one of the values above and `open` at least 1.
  - Without `person` and `wg` it holds every person with an open pull request of the age; the numbers add up to `total`.
  - With `person` and `form=3` it holds that one, whose number is `total`; it is empty where that is 0.
  - It is null with `wg`, with a person of `form=2`, while `total` is null, and while the hub has not counted the figures for the workgroups the caller reads.

The figures are stored per set of workgroups that members read (`hub.core_pull_person_figure`).
A change of a member's access makes the hub count the new set at once, and the frame `pulls` follows its commit, well within a second.
Until then every figure of a person is null, `people` is null and a list has no `total`, never a figure of the access before; the total of the whole setting stays.

## Clients

- The web client sends `form=3` with a chosen person in these three reads and no `wg` any more.
  An address of before that names a `wg` beside the person shows that person's pull requests of every workgroup.
- A hub from before refuses `form=3` with `400 request_invalid`, so during a deployment a read for a person fails and says so; the hub of this change answers it from its start on.
- A client that does not know `people` ignores it.
