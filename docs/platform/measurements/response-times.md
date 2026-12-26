# Notes on the response times

[response-times.csv](response-times.csv) holds one row per endpoint with the duration and the time of its newest measurement, and until when the row is ignored.
#2716 entered rows from runs that already existed, and for some of them the run's output did not keep everything.
This page says what such a row means; it holds until the endpoint's next measurement replaces the row.

## The time is the start of the test run

The output of seven test runs kept the duration of the request but not its time, so the row holds the start of the run.
The request itself came later, so the measurement is newer than its row says.
The rows of six of these runs are recognised by their `measured_at` on 2026-12-24:

- `17:56:02.871Z`
- `18:25:47.691Z`
- `18:37:54.447Z`
- `19:10:49.635Z`
- `19:16:06.431Z`
- `19:45:39.984Z`

The seventh run, tr-892907fc339f, gave one row, which #2716 did not name.
It is very probably `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos` with `18:48:37.193Z` of the same day.
That is derived, not read from the run: the time lies 10 seconds after a test run of the same task was requested, and it is the only row of the list between 18:40 and 18:50.

## The value is the slowest of a series on a GitHub runner

Four rows come from the logs of three GitHub runs that failed.
Their duration is the slowest request the job printed for the endpoint, not the newest one.
Their time is the first one the log of the job's database names, minutes before the request.
They were measured on the code of 2026-12-18 and 2026-12-19, with the seeded data of a timing test.

| Endpoint | Run |
|---|---|
| `POST /v1/me/approval-passkeys/register/begin` | 50334678209 |
| `POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke` | 50408601991 |
| `POST /v1/workgroups/{wg}/merge-requests/{request}/cancel` | 50408601991 |
| `PUT /v1/subscriptions/{id}` | 50440132617 |

The later run 50440132617 also measured `POST /v1/me/approval-passkeys/register/begin`.
The part of its log that was read shows no request of it at or over 100 ms and no single value, so the row keeps the last value that is known.

## The call is refused in production

`PUT /v1/device/model-credentials/{owner}/{kind}` answers no request with success today: it takes only the subscription login of one model provider, and the hub refuses that login until the owner decides (ADR-1027 section 12).
Its value of 2026-12-26 comes from a test that lifts the refusal in the test hub, so it shows the endpoint's own work and not a call of production.
