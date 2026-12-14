# HEALTH-BACKUP – `GET /v1/health/backup` publishes the state of the daily backup

- New endpoint `GET /v1/health/backup` (anon, section 4.1 of 03-api.md), request `api/health-backup.request.json` (no query parameter), body `api/health-backup.response.json`.
- New hub error code `backup_unhealthy` (503) in `enums/error-codes.json`, with the detail keys `status`, `reasons`, `last_success_at`, `last_dump_at` and `generations_fit` in `common.json` `error`.
- The hub reads the status file `agent_hub_backup.prom` that the backup script of the hub host writes atomically after every run into `AGENT_HUB_BACKUP_STATUS_DIR` (03-api.md section 2), mounted read-only into the hub container.
- The hub reads nothing else for it: no database, no other file, and it sends nothing itself; an outside HTTP monitor watches the route and alerts.
- Unset setting: `404 not_found`, as if the route were absent.
- The file is opened without waiting and read only when it is a regular file, up to 64 KiB; a larger, non-regular, non-UTF-8 or unparsable file (a line that is no `<name> <value>` gauge, a gauge named twice) counts as no file.
- A value is a whole number from 0 to 2^53 in decimal digits (`123`), as the script writes it; a sign, a fraction, an exponent or a larger number makes the file unparsable (`unknown` with `status_unreadable`), so an extreme figure never breaks the computation and never answers `503 unavailable`.
- A time of the file that the calendar cannot hold (after the year 9999) lies more than 1 hour after the hub's time: `clock_skew`, never dropped.
- `ok` and `degraded` answer `200` with `{"status","reasons":[...],"last_success_at","last_dump_at","generations_fit"}`.
- `failed`, `stale` and `unknown` answer the error body `503 {"error":"backup_unhealthy","detail":{...}}` with the same five fields as `detail`.
- A monitor alerts on a status other than `200` and warns on a `200` whose body does not hold `"status":"ok"`.
- That warning is `degraded`: the backup still works, but fewer than two further full backups fit, so the backup disk must grow or old backups must go before the space runs out.
- The times are those of the file (`null`: absent or 0); `generations_fit` is the number of further full backups that fit, one decimal rounded down, or `null` without a space verdict.
- The rule, from best to worst state (the worst reason wins; `agent_hub.health.backup`):
  - `ok`: no reason, or only `space_unknown` for an absent free space, reserve or estimate;
  - `degraded`: `space_low`, fewer than 2 further full backups fit into free space plus prunable space less the reserve; or `space_unknown` for an absent prunable space when the space without it is below the next dump or 2 further full backups;
  - `stale`: `no_success_recorded` (no complete backup, 0 or absent) or `last_success_too_old` (older than 26 hours);
  - `unknown`: `status_unreadable` (no readable file), `no_run_recorded` (no gauges of a full run) or `clock_skew` (a time of a run, of the last complete backup or of the last dump more than 1 hour after the hub's time);
  - `failed`: `last_run_failed` (the last full run was not successful) or `no_space_for_dump` (free plus prunable less the reserve is below the estimate of the next dump).
- `space_unknown` is listed when free space, reserve, the estimate of the next full run or of the next dump is absent, and when the prunable space is absent, unless free space less the reserve holds both estimates (below); a verdict that needs the missing figure is not given.
- Without free space or reserve there is no space verdict at all, and the state does not change for it (`ok`); the same for an absent estimate of the next full run or of the next dump: a script without these gauges must not warn for ever.
- An absent prunable space is different: the script leaves it out when it cannot size a folder, so it is not known and never counts as 0.
  Free space less the reserve is then a lower bound, judged against each estimate that is present.
  Below the next dump, or below 2 further full backups, the answer is `degraded` with `space_unknown` and `generations_fit` `null`, so the monitor warns, and never `failed` from the absent figure.
  When it holds both estimates, the space is certainly enough: `ok` without a space reason (`generations_fit` that lower bound).
  When it holds the one estimate that is present (exactly that figure is enough), the answer is `ok` with `space_unknown` for the absent one.
- `Cache-Control: public, max-age=30` on both answers, and each hub process reads the file at most once in 30 seconds (one computation at a time, under a lock, in a thread of the pool, never on the event loop).
  A request waits at most 10 milliseconds for the lock; while another computation runs it answers at once the last computed state while that is less than 60 seconds away from the request's time, else `unknown` with `status_unreadable`.
  A computation starts only once the cache expired, so a slow but healthy read never answers `unknown`, and a hung read is `503 unknown` within 60 seconds and holds no further thread.
  With nothing computed yet (the first requests after a start), a request waits at most 1 second for the running computation before it answers `unknown`.
  The anonymous rate limit applies as to every anonymous route.
- The answer names no path, no byte figure and no host name.
