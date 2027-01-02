# ADR-4753: An operations page of stored items

Status: Accepted (2026-12-31), on the order of the platform's owner: the platform shows its own operation on one page, on top of the monitoring it has.

- [KONZEPT](../KONZEPT.md): [E-61](../KONZEPT.md#e-61), [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: Every item of the operation is one stored row with its state, its colour and the end of its validity; jobs collect what the hub knows already, the stored results of the registered sources and the firing alerts, one route reads the rows, one content-free frame tells an open page that something changed or was measured again.

(Numbered after its pull request, `adr/README.md`.)

## Context

- What says whether the platform runs well is spread over the platform overview, two health routes, the alert rules and the log store.
- Each of these has a rule for its state already.
  A second monitoring beside them would soon contradict them.
- The repository is public: which devices and hosts exist may stand only in the hub's database.

## Decision

1. **One table for every kind of item.**
   `hub.ops_item` holds one row per item under the contract of [08-monitoring.md](../spec/08-monitoring.md) §8.1.
   `kind` and `state` are bound by their form only, so a further writer adds a kind without a migration and without a change of the page.
2. **The hub gives an existing state a colour and finds no state of its own.**
   A device has the state of the platform overview (`fleet_state`), the volume the thresholds of its alert rules, the backup and the waiting subscriptions the states of their health routes.
3. **The colour is stored with its end, and old data is never green.**
   The writers turn expired rows grey, the route serves an expired row grey, and a page that stays open turns it grey at its `stale_at`.
   A measurement dated more than a second in the future counts as ended: the clock was set back after it, and nobody knows how old it is.
   The pass that finds it so stores that end, of a source at its result too, so only a new measurement counts again once the clock has caught up.
   An item that follows from several times is as old as the oldest and dated in the future when the newest is, so the row keeps both (`measured_at`, `latest_at`).
   One time for both was the alternative; the oldest alone keeps a line green whose newest part lies in the future, and the newest alone makes it look younger than it is.
   Clocks that run more than a second apart are not provided for: every writer has the time of PostgreSQL, taken once it holds the lock.
   A row that ended is grey since that end, whenever a pass finds it, and a state that comes back after it begins anew (`changed_at`): nobody knows what was in between.
   E-101 forbids a request to work out a state.
   Comparing the stored end with the clock is none: the route of the platform overview does the same with the age of its stored answer (`outdated`).
4. **The numbers per colour and the order are stored.**
   The writers keep the row `summary` with the items in one transaction, under one advisory lock, and the rank of a colour is a generated column.
   An expired row takes the rank of grey when it is read, so it stands where it is shown.
   A writer takes the lock before it reads anything, so a pass that had to wait stores nothing older than the row it replaces.
   What it cannot read in its turn - the memory of its process, the answer of the log store - never replaces a newer stored measurement, also once that one has ended.
   The numbers and the items of an answer are read from one snapshot, so they are always of the same pass.
5. **A change and a renewed measurement are events; the page never asks at an interval.**
   A change wakes the collection after its commit, and every pass that wrote anything sends the frame `platform_operations` once to each platform admin, the people who may read the page; it says when something of the operation changed, which is nothing for anybody else.
   A device that connects anew while it is still online is such a change too, for it may name another runner or host; the signal `device.renewed` says it.
   What the timed pass of a job finds changed and no event told is logged as a defect of the event path, as the relay of the webhooks does; stored silently, a lost event would only make the page slow and nobody would learn of it.
   The line is a hint: it counts the wakes and not the changes, and remembers of a source alone what was last reported of each result; [08-monitoring.md](../spec/08-monitoring.md) §8.5 names what it misses; the regular pass repairs the state in any case.
   The number of waiting subscriptions is counted by a job of its own; what it depends on wakes that job, and a new number wakes the collection.
   Two passes of either job begin at least 0.4 seconds apart (`Job.spacing_seconds`), so a burst of heartbeats is one pass and a change that takes both jobs still arrives in under a second.
   A pass that would only move an end by less than ten seconds sends nothing; of a figure found before the turn it stores the later time, so a delayed older one still counts no more.
   So a person gets about four frames a minute while nothing changes, at most sixteen from renewals when wakes fall in between, one more for every pass that found a change, one for every evaluation of the alert rules (once a minute), and one for every query at the log store.
   A production release closes and opens devices by a command outside the hub's process; its transaction carries a notification that wakes the job in every hub process.
   It uses a channel of its own, which a hub process of the release before does not listen to: on the shared channel that process would log an error for a frame it does not know.
6. **What cannot announce itself is a sample or a passing of time, and is named as such.**
   The probe of the log access has the longest delay:

   - Source: the log store outside the hub, asked with one query that reads no log line
   - Delay: up to 300 seconds, plus at most 20 seconds of the query itself
   - Why no event: a store that is down or refuses the login sends nothing, and its interface only answers queries
   - Fastest way that remains: a shorter interval; 300 seconds is the bound the order of this page sets for the load on the store

   Its result stands only in its overwritten row, so each change is kept as the audit row `ops.log_access` with the new and the replaced state (E-66).
   The data volume and the status file of the backup announce nothing either and are read every 15 seconds.
   A device that falls silent without closing its connection is noticed by the hub's clock alone, at most 35 seconds after its last heartbeat.
   [08-monitoring.md](../spec/08-monitoring.md) §8.4 names the source, the delay, the reason and the fastest way that remains for each of the four.
7. **Two pages.**
   The landing page shows the numbers and the ten worst items, the list page every item by kind, as the rules of the calm pages want it.
   The list holds at most 500 items and says how many of how many it shows; paging is not built for a number of items the platform is far from.
   The list has a search, and the hub makes it among all its items, so an item beyond the bound is found as well.
   Its text goes in the body of `POST /v1/platform/operations/search`, as in every search of a list: no address and no log holds it.
   The words for a kind, a state and an alert rule are the client's, so it names the codes whose words hold the text.
8. **The state of a device stands in two places, an exception to [E-61](../KONZEPT.md#e-61).**
   The operations page shows one line of state per item, and a device missing there would make it no overview of the operation.
   The line shows the state and the age of its value, for an offline device its last contact, and no other value of the device.
   It links to the page of the device on the platform overview, the one place of its other values.
9. **A registered operations source is one line with its worst result.**
   The job `ops.sources` reads the stored results of [ADR-4755](4755-operations-sources-are-registered-and-report-to-the-hub.md) and writes one item per live source, of the kinds `hub_env` and `live_tests`.
   Red goes before yellow, yellow before grey and grey before green, so a missing or old result keeps a source from being green; the line names the result that decided.
   What stores a result, registers a source or retires one wakes the job after its commit, so the line follows by the event; the end of a result makes a pass due as well.
   One line per result would be up to seven for each environment: the ten worst items would then be one failed environment, and the numbers per colour would count results instead of things.
   The results stand on `/platform/operations/sources`, to which the line links; that the state stands in both places is the exception of decision 8, extended to the sources.
10. **A firing alert is one line, and silence is never taken for an all-clear.**
    The job `ops.alerts` reads the states [ADR-4754](4754-the-hub-evaluates-and-shows-the-alert-rules.md) stores and writes one item of the kind `alert` per firing series, critical red and warning yellow; it judges no rule.
    Where more series of a rule fire than the hub lists one by one, a note at the first of them says so, and no further alert is counted.
    The kind `alerts` is the evaluation itself: green only while the last evaluation holds, judged every rule the hub measures and found nothing firing, and grey when the hub stopped evaluating or never did.
    Each measured rule counts by its own row and the line is as old as the oldest of them: one rule evaluated again never makes the others look current.
    While one of these rows has ended the line is `unknown`, and a measured rule without a row counts as not judged.
    A rule the hub measures whose listed row has no data, for whatever reason, was not judged: while there is one, the line is grey in the state `not_judged` and says how many of how many measured rules that are, also beside firing alerts.
    Counting only the rules with old figures as not judged was the alternative; a rule without a series or without history is as little known to be quiet, so the line would have given an all-clear nobody measured.
    A rule without a measure in the hub is measured by a device or by the monitoring of the CI and never has data in the hub.
    Counting these as not judged was the other alternative; the line would then never be green and would say nothing.
    So they decide nothing about the line, by the catalogue and not by the words of a reason, and the line carries their number as a note in every state, also when it is green: the page hides no rule the hub does not watch.
    Every pass of `alerts.evaluate` wakes the job after its commit, and so does one of `alerts.connections` that changed the list; the end of the last evaluation makes a pass due as well.
    Here one line per result is right, unlike for a source: each firing series is a thing of its own to act on.
    The lines link to `/platform/alerts`, which shows every rule; that the firing ones stand in both places is the exception of decision 8, extended to them.
11. **No feature switch.**
    The page is on wherever the hub runs this version.

## Consequences

- Without a row the page shows its empty state; nothing in the repository fills the table.
- A stopped hub or database stores nothing, and what it stored turns grey within a minute.
- The rows are derived: a writer overwrites its item and removes the row of an item that is gone, no export carries the table, and the next passes fill it.
  What the states are derived from keeps its history where it is; only the log access had none, and the audit keeps its changes.
- A log store that fails is shown up to 320 seconds later, a silent device up to 35 seconds after its last heartbeat.
- An open page reads the route once per frame, about five times a minute while nothing changes and more often while devices or subscriptions change, each time because the hub said so.
- The health route of the waiting subscriptions gains from the wakes too: its count is no longer up to 60 seconds old after a stored change.

## Alternatives considered

- **Work the items out with the request**: E-101 forbids it, and a request would wait for the log store.
- **Keep the stored colour without an end**: a stopped job would leave its last green for good.
- **A row per colour count, counted by the page**: neither a request nor a client counts (E-101).
- **Let the page ask every few seconds, as the platform overview does, or shortly before the first end**: E-105 wants the event.
- **One line per result of a source**: see decision 9.
- **One job for everything**: a log store that answers slowly would hold up the state of the devices for up to 20 seconds.
