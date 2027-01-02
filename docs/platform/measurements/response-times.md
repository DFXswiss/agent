# Notes on the response times

[response-times.csv](response-times.csv) holds one row per endpoint with the duration of the slowest request of its last fed log, the time of the newest request of that log, until when the row is ignored, and the maximum of the endpoint with its reason.
A row renewed since the last measuring run stands in an entry of the folder [response-times](response-times/README.md), and `python3 scripts/response_times.py --show` prints the list with them.
A measurement in a test VM is a log of one request.

## The maximum of a row

- Every single request stays within the `max_ms` of its own row.
  The default is 500 ms (`DEFAULT_MAX_MS` in `scripts/list_entries.py`, the one place of that number), and every endpoint has it in its row.
- An endpoint may get more when that is justified: `max_reason` then says why.
  Without a reason the check of the list is red; a maximum below the default needs none.
  That an endpoint is slow today is no reason.
- `python3 scripts/response_times.py --maximum "<endpoint>" <ms> "<reason>"` sets both and writes the hub's table (`src/agent_hub/http/maximum_table.py`), by which the hub judges and flags each request (`max_ms=` and `budget=` in its line).
- No measurement and no entry changes a maximum: it stands in the CSV file alone.
- A statement behind an endpoint has the default, or the endpoint's maximum where that is higher.
- A value over the maximum is a priority 1 defect and gets repaired; its row may be ignored until a time ahead meanwhile.

This page says what a row means where the row alone does not tell it; a note holds until the endpoint's next measurement replaces the row.

## Rows of measured work

- A row `WORK <name>` holds a figure of the hub that a test measured before ADR-3753 took the bound out of the tests and that no endpoint row gives: a statement of a job, a step of the read log, a read beside a held lock, or routes measured in a state their own rows' tests do not build, such as the counter routes at a backlog (`WORK tasks.counts_backlog`).
- [measured-work.csv](measured-work.csv) names each such work with the one test that measures it, and `python scripts/measure_response_time.py "WORK <name>"` enters the slowest figure that test wrote (`tests/platform/hub/measured.py`).
- The row is judged like a route's: 72 hours and its own maximum, and the measuring run of develop renews it.
- The test fills its own data, mostly less than production holds, so its figure can lie below production's, as for a route.
- The first rows came with #3804 for the checks #3764 took out of the tests.

## A fed log of the hub

- `scripts/response_times.py` judges an endpoint by the slowest request of the fed log, because the maximum holds for every single request.
- The hub writes a duration with one decimal, so a request of 500.04 ms reads `ms=500.0 max_ms=500 budget=over`; the script honours the flag and enters 500.01 ms, over the maximum.
  The same holds for a maximum with more decimals: `ms=500.0 max_ms=500.03 budget=over` enters 500.04 ms, so the verdict of the hub stands and the row keeps its `ignored_until`.
- `request-counts.csv` beside the list keeps how many requests the endpoint had in its last fed log of more than one request and how many were over its maximum (`over_max`); the first feed creates it.
  A count of the time before 2026-12-30 said how many were over 100 ms and proves nothing about the maximum, so the one that stood there went with `--judge`.
  A log with a single request of the endpoint, from a test VM or from production, writes no count: its row says everything, a slow one is named when it is fed, and the older count stays with its own time.
- A feed says something only about the requests in its window, so the window covers 24 hours, a whole day with its peak.
  The hub's container log holds only a few minutes, so the operator follows it for that time: `timeout 24h docker logs --timestamps --follow <hub container> 2>&1 | python3 scripts/response_times.py`.
  The command only reads the log, and the script writes once, at the end.
- A release replaces the container and ends its log, so the window starts after the release and ends before the next one.
- A short feed after a long one replaces its rows and its counts: a window of a few minutes is no proof that a violation is gone.
- The rows entered before #3182 (2026-12-27) hold the newest request alone, until the next feed or measurement replaces them.

## A row of the volume scenes

- `python scripts/measure_response_time.py --volume` runs the scenes of `tests/platform/hub/volume` as one measuring run and enters each route they answered with the slowest of its requests, like a fed log (ADR-3753 takes over what #3763 took out of those tests).
  Its standard output gives each route's slowest request with the time of the route's newest one and the mark `scene=volume`, so feeding it again with `--keep-production` enters the same row and the same value of `volume-values.csv`, also in another checkout.
- Its rows are measured at a volume like production's for the tables the scenes fill; every request a scene sends counts, those of its seed included, and a production value over its maximum stays unless the scene was slower.
- A statement over the maximum of its request runs inside that request, so the request's row is over it as well.
- A step of a job, a lock hold or a statement of a job or after an answer has no row: the measuring run fails its scene and names each one, and nothing else records it yet.
  That holds for a step of `workitems.follow` over the default maximum whose statements each stayed within it too (`Steps.over`, pinned by `tests/platform/hub/volume/test_measured_whole.py`).
- A value of the scenes over the maximum of its row also goes into [volume-values.csv](volume-values.csv), and a route the scenes measured within it leaves the file; only such a run, or its marked output fed again, changes that file, and only with a measurement that would replace the route's row: an older one, or a faster one of the same time, leaves the value.
- `--keep-production`, which the measuring run of develop uses, keeps such a row as it keeps a value of production and as long (next section).
  No row of the list of heavy test runs shows such an overrun, because a duration makes no test run red (ADR-3753).
  So once the row holds a faster value, `volume-values.csv` alone keeps the overrun, and the check of the response times names it.
- Not covered: cold cells with an empty page cache, the tables a scene leaves empty, and the routes no scene calls; their rows come from the small database of a single measurement.

## A slow value of production stays for a time

[production-values.csv](production-values.csv) holds a value measured in production for each endpoint that was over its maximum there and whose slow request is known with its time.
Of the 14 calls of [V-PR5135](../hub-call-inventory/V-PR5135.md) it holds one, `GET /v1/device/github-mirror/{owner}/{name}/actions/runs` with 580.8 ms: of the other 13 no request over the maximum is known with its time.
A run that measures endpoints no change touches enters its values with `--keep-production` (`scripts/response_times.py`): a faster value of a test VM leaves such a row and its ignore as they are, and the same holds for a value of [volume-values.csv](volume-values.csv).
While the row is ignored it holds no release back, however old it is.
Nobody renews such a row, so the measuring run leaves it only while it holds nothing back until the values of the next night can be merged: its ignore still holds 48 hours ahead, or the value is at most 24 hours old.
After that the run enters the value of the test VM, and a value within the maximum ends the ignore as everywhere.
`production-values.csv` keeps the slow value, and `scripts/response_times_check.py` names it with its time for as long as it stands there, whatever the row holds.
It names the values of [volume-values.csv](volume-values.csv) the same way, in the report and in the JSON of the check, and neither list decides its result.
Its first line, which is also the commit status and the JSON entry of `scripts/list_checks.py`, counts both, such as `0 over maximum, 2 in production, 1 at volume`.
While the check does not pass, these counts stand before the reasons, because a commit status is cut at its end.

A row that left the list and came back holds no run, except when its line in the CSV file is its value of `production-values.csv`: then it holds that one again ([ADR-3245](../adr/3245-two-branches-never-conflict-in-a-result-list.md) point 3).

`python3 scripts/response_times.py --judge` took the values within the maximum out on 2026-12-30, when every endpoint got its own maximum: 11 of 18 left.
`GET /v1/device/workgroups/{wg}/operations` stays with 616.8 ms.
Six more stay although their value itself is within 500 ms, because it holds the newest request alone and the log of the next section shows a slower one of production over 500 ms: `GET /v1/device/core-repos`, `POST /v1/device/github-budgets`, `GET /v1/device/github-events`, `POST /v1/device/notices/{id}`, `POST /v1/device/pr-involvement` and `PUT /v1/device/telegram/{owner}`.
They were named to `--judge`, so a small test database does not hide them; each needs a fed log of production without a request over its maximum, or a repair.
The same call on 2026-12-31 took out the three values the volume scenes had entered that day under the former bound of 100 ms, each within its maximum of 500 ms: `GET /v1/orgs/{org}/boards/{board}/columns/{column}/cards` with 129.4 ms, `GET /v1/orgs/{org}/boards/{board}/view` with 170.7 ms and `POST /v1/tasks` with 131.5 ms.
So [volume-values.csv](volume-values.csv) holds no value now.

## A single fast request of 2026-12-27 proves nothing

This section is of the time when one bound of 100 ms held for every endpoint; its figures stay as they were measured.

#3174 read the hub's log of production of 2026-12-27, 04:20:45 to 04:27:05 UTC, for the ignored device rows.
In that window 11,794 of about 25,650 device requests took more than 100 ms, so one fast request does not show that its endpoint keeps the bound.
Until #3182 `scripts/response_times.py` recorded the newest request alone and took the ignore back when that one was within the bound, however many others of the same log were over it.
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
`GET /v1/device/github-events` had 859 of 2,223 requests over 100 ms, the slowest 779.1 ms and the newest 131.3 ms; its row holds a value of a test VM, and `production-values.csv` keeps the endpoint named.
The newest request alone is not entered: it is older than the row and within the maximum of 500 ms, so neither list would take it, and it proves nothing beside the 779.1 ms of the same log.

## The call is refused in production

`PUT /v1/device/model-credentials/{owner}/{kind}` answers no request with success today: it takes only the subscription login of one model provider, and the hub refuses that login until the owner decides (ADR-1027 section 12).
Its value of 2026-12-26 comes from a test that lifts the refusal in the test hub, so it shows the endpoint's own work and not a call of production.
