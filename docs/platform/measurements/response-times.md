# Notes on the response times

[response-times.csv](response-times.csv) holds one row per endpoint with the duration of the slowest request of its last fed log, the time of the newest request of that log, and until when the row is ignored.
A measurement in a test VM is a log of one request.
This page says what a row means where the row alone does not tell it; a note holds until the endpoint's next measurement replaces the row.

## A fed log of the hub

- `scripts/response_times.py` judges an endpoint by the slowest request of the fed log, because the bound of 100 ms holds for every single request.
- `request-counts.csv` beside the list keeps how many requests the endpoint had in its last fed log and how many were over 100 ms; the first feed creates it.
- A feed says something only about the requests in its window, so the window covers 24 hours, a whole day with its peak.
  The hub's container log holds only a few minutes, so the operator follows it for that time: `timeout 24h docker logs --timestamps --follow <hub container> 2>&1 | python3 scripts/response_times.py`.
  The command only reads the log, and the script writes once, at the end.
- A release replaces the container and ends its log, so the window starts after the release and ends before the next one.
- A short feed after a long one replaces its rows and its counts: a window of a few minutes is no proof that a violation is gone.

## A slow value of production stays

[production-values.csv](production-values.csv) holds the values over 100 ms that were measured in production.
A run that measures endpoints no change touches enters its values with `--keep-production` (`scripts/response_times.py`): a faster value of a test VM leaves such a row and its ignore as they are.
While the row is ignored it holds no release back, however old it is; when the ignore ends, it counts again.

## The call is refused in production

`PUT /v1/device/model-credentials/{owner}/{kind}` answers no request with success today: it takes only the subscription login of one model provider, and the hub refuses that login until the owner decides (ADR-1027 section 12).
Its value of 2026-12-26 comes from a test that lifts the refusal in the test hub, so it shows the endpoint's own work and not a call of production.
