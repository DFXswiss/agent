# HEALTH-BACKUP – `GET /v1/health/backup` publishes the state of the daily backup

- New endpoint `GET /v1/health/backup` (anon, section 4.1 of 03-api.md), request `api/health-backup.request.json` (no query parameter), body `api/health-backup.response.json`.
- The hub reads the status file `agent_hub_backup.prom` that the backup script of the hub host writes atomically after every run into `AGENT_HUB_BACKUP_STATUS_DIR` (03-api.md section 2), mounted read-only into the hub container.
- The hub reads nothing else for it: no database, no other file, and it sends nothing itself; an outside HTTP monitor watches the route and alerts.
- Unset setting: `404 not_found`, as if the route were absent.
- The file is read up to 64 KiB; a larger, non-UTF-8 or unparsable file (a line that is no `<name> <value>` gauge, a gauge named twice) counts as no file.
- Body: `{"status","reasons":[...],"last_success_at","last_dump_at","generations_fit"}`; the times are those of the file (`null`: absent or 0), `generations_fit` the further full backups that fit, one decimal rounded down, or `null` without a space verdict.
- `status` `ok` and `degraded` answer `200`; `failed`, `stale` and `unknown` answer `503` with the same body, not the error body, so a monitor that only reads the status code alerts on every bad state.
- The rule, from best to worst state (the worst reason wins; `agent_hub.health.backup`):
  - `ok`: no reason, or only `space_unknown`;
  - `degraded`: `space_low`, fewer than 2 further full backups fit into free space plus prunable space less the reserve;
  - `stale`: `no_success_recorded` (no complete backup, 0 or absent) or `last_success_too_old` (older than 26 hours);
  - `unknown`: `status_unreadable` (no readable file) or `no_run_recorded` (no gauges of a full run);
  - `failed`: `last_run_failed` (the last full run was not successful) or `no_space_for_dump` (free plus prunable less the reserve is below the estimate of the next dump).
- `space_unknown` is listed when free space, reserve, the estimate of the next full run or of the next dump is absent; a verdict that needs the missing figure is not given, and the state does not change for it.
- The prunable space counts 0 while the script does not write it.
- `Cache-Control: public, max-age=30`, and each hub process reads the file at most once in 30 seconds; the anonymous rate limit applies as to every anonymous route.
- The answer names no path, no byte figure and no host name.
