# Notes on the response times

[response-times.csv](response-times.csv) holds one row per endpoint with the duration and the time of its newest measurement, and until when the row is ignored.
This page says what a row means where the row alone does not tell it; a note holds until the endpoint's next measurement replaces the row.

## A slow value of production stays

[production-values.csv](production-values.csv) holds the values over 100 ms that were measured in production.
A run that measures endpoints no change touches enters its values with `--keep-production` (`scripts/response_times.py`): a faster value of a test VM leaves such a row and its ignore as they are.
While the row is ignored it holds no release back, however old it is; when the ignore ends, it counts again.

## A single fast request of 2026-12-27 proves nothing

#3174 read the hub's log of production of 2026-12-27, 04:20:45 to 04:27:05 UTC, for the ignored device rows.
In that window 11,794 of about 25,650 device requests took more than 100 ms, so one fast request does not show that its endpoint keeps the bound.
`scripts/response_times.py` records the newest request alone and takes the ignore back when that one is within the bound, however many others of the same log are over it.
So #3174 entered the newest request only where it is over 100 ms; the six other endpoints keep their slow row of 2026-12-24 and its ignore.
All requests of these endpoints in the window:

| Endpoint | Newest (ms) | Requests | Over 100 ms | Slowest (ms) |
| --- | --- | --- | --- | --- |
| `GET /v1/device/contexts/{object}` | 90.9 | 3 | 1 | 167.3 |
| `GET /v1/device/contexts/{object}/chunks/{index}` | 14.6 | 79 | 30 | 390.4 |
| `GET /v1/device/core-repos` | 159.9 | 142 | 43 | 736.0 |
| `GET /v1/device/credentials/{owner}/{kind}` | 29.5 | 49 | 9 | 153.5 |
| `GET /v1/device/fix-orders` | 33.4 | 45 | 12 | 263.6 |
| `POST /v1/device/github-budgets` | 402.6 | 488 | 236 | 873.2 |
| `POST /v1/device/notices/{id}` | 41.3 | 14 | 8 | 778.0 |
| `POST /v1/device/pr-involvement` | 362.3 | 86 | 53 | 837.2 |
| `POST /v1/device/pr-links` | 110.4 | 3 | 2 | 159.5 |
| `GET /v1/device/tasks/{task}/monitor/check/{version}` | 111.8 | 1 | 1 | 111.8 |
| `GET /v1/device/tasks/{task}/monitor/runs/{run}/sealed` | 36.4 | 1 | 0 | 36.4 |
| `PUT /v1/device/telegram/{owner}` | 177.1 | 141 | 48 | 766.6 |

The newest request of `GET /v1/device/credentials/{owner}/{kind}` was answered with 404 and that of `PUT /v1/device/telegram/{owner}`, which its row holds, with 403.
`GET /v1/device/pr-links/{wg}/{epoch}/{tag}` had no request in the window and keeps its row of 2026-12-24.
`GET /v1/device/github-events` had 859 of 2,223 requests over 100 ms, the slowest 779.1 ms; its row is still the 3.1 ms of a test VM.

## The call is refused in production

`PUT /v1/device/model-credentials/{owner}/{kind}` answers no request with success today: it takes only the subscription login of one model provider, and the hub refuses that login until the owner decides (ADR-1027 section 12).
Its value of 2026-12-26 comes from a test that lifts the refusal in the test hub, so it shows the endpoint's own work and not a call of production.
