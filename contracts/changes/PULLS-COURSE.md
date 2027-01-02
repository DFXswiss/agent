# PULLS-COURSE – the course of the open pull requests counts what the page's total counts

The order of 2026-12-31: at every point the line over time counts the same repositories, person, age and kinds as the total of the page "Pull Requests", and it has no step where the hub began to count a repository.
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 17.
It extends [PULLS-PERSON-BARS](PULLS-PERSON-BARS.md); there is no feature switch.
Since [PULLS-RELEASES-NOT-COUNTED](PULLS-RELEASES-NOT-COUNTED.md) neither the total nor any point of the line counts a release pull request.

## `GET /v1/orgs/{org}/pulls/open-history` with `form=3`

- `person` means what it means for the total with `form=3`: a user ID over every workgroup the caller reads, `none` or `hidden`; `mine` is the caller.
  Absent it is everyone.
- `wg` is `400 request_invalid` at `/wg`: no line of one workgroup is stored.
- `days` and `age` are as before.

The answer is `{slot_seconds, days, counts, state, counted_at, failed_since, held_since, points}`:

| Field | Holds |
|---|---|
| `counts` | the filter the points count: `{wg: null, person, age}` |
| `state` | `ready`, `building` or `none` |
| `counted_at` | when the hub last checked the page's total, null before the first time |
| `failed_since` | since when the hub's read of GitHub fails; null while none does |
| `held_since` | since when the hub's budget of requests to GitHub holds such a read; null while it holds none |
| `points` | `[{at, open}]`, oldest first; empty unless `state` is `ready` |

- `ready`: one point at the start of each slot of 30 minutes of the window, and the page's total as the last point, at `counted_at`.
  No point is newer than the total: a slot that begins after `counted_at` is in no answer until the total is counted again.
  `counted_at` moves also while the hub is behind with one repository, because the total follows the others then; the `counted_at` of `open-counts` stays at the last check of all of them.
  `failed_since` and `held_since` are then of any repository the points count: its newest check at GitHub is missing, and the points hold what the hub knows.
  Until 2027-01-01 both were null here.
- `building`: the past of the repositories that count now is not worked out yet, or the hub has not counted it for the workgroups the caller reads or up to the slot of the total.
  `failed_since` and `held_since` are then of a past the course waits for.
  With `failed_since` the page also says since when the hub gets no usable answer from GitHub; the hub tries again every five minutes.
  With `held_since` it says since when the hub waits because few of its requests to GitHub are left; the read goes on by itself.
- `none`: the page counts no repository; `failed_since` and `held_since` are null.
- A point counts a pull request for the person who is responsible for it today, also in the past, because the hub does not know who was responsible then.

The hub sends the live frame `pulls` when a course changes, when such a read fails or begins to be held, and when one succeeds after that, so a page that was told `building` or of a missing check reads again when that is over.

The web client reads the total and the course together and shows them at once: where the last point is not the total, because a pull request opened or ended between the two answers, it reads both again.
After three such tries it shows the total, says why there is no line and offers to read again.

## The former answer

`form=2`, and no `form` without a person, answer the former snapshots as before, for a page opened before the deployment.
The web client asks for `form=3` alone.
A hub from before refuses it with `400 request_invalid` at `/form`, so during a deployment the read of the chart fails and says so.
