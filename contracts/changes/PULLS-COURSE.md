# PULLS-COURSE – the course of the open pull requests counts what the page's total counts

The order of 2026-12-31: at every point the line over time counts the same repositories, person, age and kinds as the total of the page "Pull Requests", and it has no step where the hub began to count a repository.
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 17.
It extends [PULLS-PERSON-BARS](PULLS-PERSON-BARS.md); there is no feature switch.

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
| `counted_at` | when the hub counted the page's total, null before its first count |
| `failed_since` | since when the read of a past the course waits for fails; null while none does and unless `state` is `building` |
| `held_since` | since when the hub's budget of requests to GitHub holds such a read; null while it holds none and unless `state` is `building` |
| `points` | `[{at, open}]`, oldest first; empty unless `state` is `ready` |

- `ready`: one point at the start of each slot of 30 minutes of the window, and the page's total as the last point, at `counted_at`.
- `building`: the past of the repositories that count now is not worked out yet, or the hub has not counted it for the workgroups the caller reads.
  With `failed_since` the page also says since when the hub gets no usable answer from GitHub; the hub tries again every five minutes.
  With `held_since` it says since when the hub waits because few of its requests to GitHub are left; the read goes on by itself.
- `none`: the page counts no repository.
- A point counts a pull request for the person who is responsible for it today, also in the past, because the hub does not know who was responsible then.

The hub sends the live frame `pulls` when a course changes and when such a read fails or begins to be held, so a page that was told `building` reads again when it is ready.

## The former answer

`form=2`, and no `form` without a person, answer the former snapshots as before, for a page opened before the deployment.
The web client asks for `form=3` alone.
A hub from before refuses it with `400 request_invalid` at `/form`, so during a deployment the read of the chart fails and says so.
