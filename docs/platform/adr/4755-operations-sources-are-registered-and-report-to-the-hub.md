# ADR-4755: Operations sources are registered in the hub, which probes them and takes their reports

Status: Accepted (2026-12-31), on the owner's order of that day for an operations dashboard of the platform.
Amended on 2027-01-01 (#5107): a source says what it has, and a run names its single tests ([amendment](#amendment-2027-01-01-5107)), which changes points 4 and 7.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: Which hub environments exist is data of the hub; it reads their public health in the background, takes signed-in reports of what cannot be seen from outside, and never shows a missing or old result as good.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The platform has several hub environments, and nobody sees in one place whether each of them, its database, its tunnel and its backup are well.
- The hub already answers `GET /v1/health` and `GET /v1/health/backup` without a sign-in, and an outside monitor and Grafana read them.
- The log access of an environment, the machine it runs on and the results of the live tests cannot be read from outside.
- The repository is public, so it must not say which environments, machines or addresses exist.

## Decision

1. **A source is a row, never a file.**
   A platform operator registers a hub environment with its public origin, or the live tests, over the Agent API or its command (`agent-platform platform source add`).
   No migration, setting, test or document names a real one, and the list is answered only to platform admins.
2. **The hub probes the public address.**
   The job `ops.probe` reads the two health routes of every live environment once a minute, never inside a request.
   `200` means that hub, database and tunnel are good, and `503 unavailable` in the hub's own error form that the hub answers while its database fails.
   No connection, or an answer that is not the hub's, makes hub and tunnel red as "not reachable through its public address".
   The JSON of a gateway is not the hub's either: an answer counts only with every field of its contract and no other one, or as a refusal the route gives, and a good backup answer the hub's own rule would not give is grey.
   A later field of one of these two answers is therefore known to the hub that probes before another one sends it.
   From outside a dead tunnel and a dead hub look the same, so the page says exactly this and does not guess which of the two it is.
3. **The probe is bounded.**
   It speaks `https` only, follows no redirect and sends no secret.
   It resolves the name once, refuses it when any address is not public, and connects to exactly the address it checked.
   One read ends after 8 seconds, the resolution of the name included, and takes at most 16 KiB.
   Each read has a connection of its own, so two environments behind one public address never share one that was checked for the other's name.
   An unexpected error of one environment is logged by its ID and holds up neither the others nor the expiry of old results.
4. **What the outside cannot see is reported.**
   `POST /v1/ops/reports` takes three closed bodies: the use of the host, the log access, and the end of a run of the live tests.
   A report overwrites the one row of its source and kind, unless the hub has a newer measurement.
5. **The report token belongs to the hub that shows the page.**
   That hub makes the token, answers it once and keeps only its SHA-256.
   The token lies with the reporter on the host of the other environment, readable by that reporter alone, and never in the settings of that environment's hub.
   It writes only the values of its own source, reads nothing and opens no other route.
   So the rule that a development or staging hub never gets a secret, a key or data of production stays whole: its hub process never holds the token.
   What a stolen token can do is to report wrong figures of this one source, until an operator retires the source.
6. **Every refusal looks alike.**
   A missing, unknown or retired token and a kind the source may not send all answer `401 unauthorized` without a detail.
   So an answer reveals no name, no origin and not whether a source exists.
7. **Green needs good and fresh data.**
   The hub stores the colour and `stale_at` with each result, and a source begins with grey rows for everything it should have.
   Results of the probe and of the host count for 3 minutes, of the log access for 15 minutes and of the live tests for 26 hours, the slack of the daily backup.
   The job turns an older row grey; the list answers it grey from `stale_at` on, also between two passes, and the page turns it grey at that moment by itself.
8. **The bounds of the host are those of the data volume.**
   CPU, memory and disk are yellow from 80 % and red from 90 % ([08-monitoring.md](../spec/08-monitoring.md) section 5), and the worst of the three decides.
   The CPU has a closer rule for the start of sessions (`CPU_FULL_BUSY`), whose bound is 90 % as well.
9. **A run of the live tests that checked nothing is grey.**
   Exit code 3, or a run without any test, is neither passed nor failed.
10. **The page learns of changes by an event.**
    For every result it stores, also one that says the same as before, the hub sends the empty frame `platform_ops_sources` to each platform admin; a pass of the job sends one for all its results.
    The page reads the list again then, so the new `measured_at` and `stale_at` reach it by the event and it never reads by a timer.
    The only timer of the page turns a result grey at `stale_at` and makes no request.

## The one minute of the probe

- The source of the news is another hub, and it has no channel that tells this hub of its state.
  An environment that fails cannot send an event about its own failure.
- The state of a remote service is therefore a measured quantity like a load, and the job samples it.
- The fastest remaining way is a shorter period: a result can be as old as one minute and one read.
- What the hub stores, from a pass or from a report, reaches the open pages at once by the frame; the browser has no period.

## Consequences

- The page is served by one hub and is down when that hub is down.
  The outside monitor of `GET /v1/health` stays necessary and is not replaced.
- The hub's own environment can be registered like any other; it is then judged through its public address.
- Replaced results stay in `hub.row_history`; of the host only a change of state is kept, because the next report carries the figures again.
- Neither table is in an organization's export, and the audit names a source by its ID and kind only.
- A restored hub starts without sources, and an operator registers them again.

## Alternatives

- **A list of environments in the settings of the hub**: refused, because settings reach the repository and the logs, and a new environment would need a release.
- **Reading Prometheus or the log store of each environment**: refused, because this hub would need an access to each of them.
- **A signed device key for the reporter**: refused, because a device key opens the device API, and the reporter needs one route only.

## Amendment (2027-01-01, #5107)

1. **An environment without a log store has no result of it.**
   The operator registers the environment with `log_store` false, and then the source gets no row `log_access`: the page shows nothing for it, neither grey nor green, and its other results decide its line on the operations page.
   Its token may not send that report, like any other kind the source may not send (point 6).
   Only the registration decides; a log access that never reports stays grey and is never taken for a missing log store.
2. **Live tests count by their interval.**
   The operator registers them with `interval_seconds`, from one minute to one day, a day without it.
   A run counts for three intervals after its end, at most the 26 hours of point 7, so tests that run every five minutes and stop are seen after 15 minutes.
3. **A run may name its single tests.**
   The report `live_tests` takes up to 200 of them, each with a name of at most 120 characters, a group of at most 60, `passed` or `failed`, and its duration.
   `passed` and `failed` go on counting the whole run, and a report that names more tests of a result than it counted is refused.
   A report has at most 64 KiB; names with many letters outside ASCII can pass that before the 200th test.
   A report without them is as valid as before, so the hub may be released before a reporter.
   A hub from before this amendment refuses a report with them: with `400`, or with `413` above its limit of 2 KiB.
   A reporter may therefore be released before the hub only if it sends the same report again without them after either answer.
   The page shows the failed ones at once and the passed ones on demand.
4. **The history keeps the failed tests, not the passed ones.**
   The failed ones stand in the value of the result, which `hub.row_history` keeps.
   The passed ones have a column of their own that it does not keep, as it does not keep the moving figures of a host: a run every five minutes would otherwise add all of them each time.
   How many passed stays in the history with the counts; the names and durations of the passed tests of a replaced run are gone.
5. **A registration does not change.**
   Another interval or a new log store is a new registration under the same name, with a new token.
   A hub from before this amendment refuses `log_store` and `interval_seconds`, so a source that needs one is registered only after the release of the hub.
   A source registered before this amendment keeps what it had: a log store is expected, and its runs count for 26 hours.

Each tested environment stays a source of its own.
The report `host` names one disk; a second disk of the machine, such as one for backups, is not reported.

Refused alternatives:

- **The interval in each report**: refused, because the time until a missing run is seen would then follow from the last run of the very tests that stopped.
- **Dropping the log access when nothing reports it for some time**: refused, because a reporter that broke would then look like an environment without a log store.
- **A route of its own for the single tests**: refused, because the list answers stored rows, and 200 tests for each of at most 20 live sources stay within its bounds; a retired source is answered without the passed ones.
