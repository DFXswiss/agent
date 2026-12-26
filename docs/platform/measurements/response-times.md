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

## The call is refused in production

`PUT /v1/device/model-credentials/{owner}/{kind}` answers no request with success today: it takes only the subscription login of one model provider, and the hub refuses that login until the owner decides (ADR-1027 section 12).
Its value of 2026-12-26 comes from a test that lifts the refusal in the test hub, so it shows the endpoint's own work and not a call of production.
