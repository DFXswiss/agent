# ADR-5092: A job stores the model list of an organization

Status: Accepted (2027-01-01), to repair a finding by rule E-101 that a later review of #4899 made.

- [KONZEPT](../KONZEPT.md): [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105), [E-87](../KONZEPT.md#e-87), [E-66](../KONZEPT.md#e-66), [E-58](../KONZEPT.md#e-58)
- Deviates from DESIGN.md: no
- Summary: The hub computes the model list of each organization for each of its members in the background, stores it in one row and answers `GET /v1/orgs/{org}/models` with that row alone.

(Numbered after its pull request, `adr/README.md`.)

## Context

- `GET /v1/orgs/{org}/models` is the one list of the models a person may choose for a task ([ADR-641](641-choose-the-model-of-every-task.md) section 4).
  It names per model each access with its state, the result for a picker (`state`, `until`, `selectable`) and, for a model that only DFX access runs, the result for a task without a pin (`unpinned`, [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md)).
- The hub computed all of it while it answered the request: it read the settings, the records, the readings and the limits and judged every model.
  E-101 allows no shown state to be computed when a page asks for it.
- The repository already keeps such a result in one way: a job writes one row per person and the request reads it ([ADR-4570](4570-keep-the-figures-a-small-view-shows.md)).

## Decision

1. **One row per organization and person, made by one job.**
   `hub.org_model_list` holds the answer as the page shows it, for every active human member of an organization, with the time of its computation.
   Two jobs alone write it, `models.lists_named` and `models.lists` (decisions 3 and 10), at most 40 pairs of an organization and a person per pass.
   Each pair is computed by the function that computed the answer before (`choice.org_models`), in a transaction that locks nothing, and stored in a short one of its own.
2. **The request reads one row.**
   It checks the right `org:member` and reads the row by its key.
   The answer is the stored row with one more field, `computed_at`.
   A row older than five minutes is not answered.
   Without a row the answer holds the person's stored default, no model, no withheld model and `computed_at` null; nothing is computed for it.
3. **A row is computed again when the write that changes it is committed** (E-105), by the job `models.lists_named`.
   Every such write names the rows it concerns after its commit (`agent_hub.models.listnames.named`), in memory and without a statement, and wakes the job, whose pass begins at once; a burst of wakes is one pass every 0.2 s.
   - The person's own settings and records: the request keeps the change in `hub.access_pending` and sends the signal `access.pending`; the pass finds those rows in the database.
   - An entry of an organization's log (a member, a device, a grant) and a new epoch of an owner: the signal `access.candidate_rows` names the organization or the person.
   - A stored reading of a quota, a limit the hub makes from what a session's gateway observed, and a block an answered request ends: the outbox handler names the access key the fact is kept under.
     Each row keeps the access keys its computation read (`access_keys`, collected where the limits of an access are read), so exactly the rows that depend on the key are computed: the owner's for an own subscription, those of every organization whose pool holds the record for a further one.
   - A device that goes online or offline, is certified, decertified, paused or retired, and a DFX key that is issued or revoked: the signals of the device and the writers of the key name the device or the organization; a device stands for the organizations it is or was a member of.
   - A record or its use and an entry of the platform log may concern every organization: every row is computed again, by the job `models.lists`, woken at once (at least 2 s after its last pass); so are all rows after the start of the hub, which reads the catalog of a release and its switches.
4. **A state does not stay beyond its time.**
   The row keeps the earliest `until` its answer names, as `due_at`.
   The named job asks its loop for its next pass at the earliest such time of all rows (`agent_hub.jobs.next_pass`: one wait of the loop set to that moment, not a poll) and computes the row then.
   So `quota_used_up` with a past `until`, or a deferral that has ended, is replaced at that moment, and `computed_at` says from when the answer is.
5. **A choice is never decided from the stored list.**
   `PUT /v1/tasks/{task}/model` and the creation of a task read the catalog, the pin and the accesses themselves, as before.
   A model the stored list still calls selectable and the data no longer allows is refused there.
6. **Nothing of the list changes.**
   Every field of the answer is as before, with `unpinned`, with the result of a model of the family `openrouter` judged by DFX access alone, and with the switch `multi_agent` on and off.
   No feature switch guards the change.
7. **A stored list reaches the open pages as an event** (E-105).
   After the commit of a row the job sends the frame `org_models` of `GET /v1/stream` to the user channel of the row's person, with the organization and the time of the computation and no model.
   It sends it when the row is the person's first of the organization, says something else than the row before, or follows a row too old to be answered; the statement that stores the row reads the one before by its key and compares.
   A row computed again with the same content sends nothing, so the 60 s are no frame a minute.
   Every view that shows the list reads it again on that frame and after a reconnect of its stream; no timer reads it.
8. **A stored model is never replaced while the list is not there.**
   While the answer names no time, a picker keeps showing the model that is stored or preset, by its ID, and the form "New task" sends the model of the workgroup's default agent as it is: the hub decides from the data itself and refuses what is not allowed.
9. **A pass that is behind says so.**
   A pass that took as many pairs as it may, in which a pair failed, or that found a row too old to be answered writes one log line, `models.lists_behind`, with the number of such rows and the age of the oldest; the last two cases as a warning.
10. **The 60 s clock is a safety net that logs what it finds** (E-105 point 6).
    The job `models.lists` also runs every 60 s and computes every row older than that, a missing row first.
    A row it finds changed although no event named it is a defect of the event path and is logged as one, `models.lists_event_missed`, with the organization, the person and the age of the row.
    It is the one timed pass; the named job has no timed work beside the wait for the earliest `due_at`.
11. **A hub process without the jobs tells the ones that run them.**
    The names live in the memory of the process whose job computes them.
    Where no such job runs (a process started without its periodic jobs), `named` hands them to the other hub processes over the PostgreSQL bus, as the internal frame `org_models_named` on the channel `hub_stream`, sent by the bus's own thread after the commit; each receiving process keeps the names and wakes its jobs.
    It is given to the live services of the process directly and not to the publisher of the frames for browsers and devices, and it is never delivered to a stream.
    Names nobody takes stay bounded: beyond 10,000 kept names every row is asked for instead.
    A process that runs the jobs computes what its own writes name and tells nobody: the frame `org_models` of the stored row reaches the streams of every process.
12. **What the person changed is computed outside every other pass.**
    The named job is a job of its own, so its pass waits neither for the 2 s spacing nor for a running pass of the job that computes every row.
    A test runs the job's loop and measures the time from the answer of `PUT /v1/me/settings` to the stored row and the frame: below one second.
13. **What still depends on the safety net**, stated as E-105 point 7 asks, for the owner to decide before the merge.
    Each is a source without an event today; the fastest way that remains is the pass after 60 s, which logs the change it finds.
    - The silence of a device: a device that stops sending counts as offline once its last heartbeat is older than the online window.
      Nothing is written at that moment; the existing job of the presence ends the connection a few seconds later and sends `device.presence`, which the lists follow at once.
    - Whether a device of the organization runs sessions on a further subscription or opens a login of the second program (`shared.own_startable`, `shared.takes_further`, `opening.yields_in`): read from the sessions and the features of the devices, whose writers send no signal that names an organization for this.
    - A refusal of the runner of one device (`access_refused`): it holds for sessions on that device and is not part of the state of a subscription the list shows; it is not named.
    - The day the provider retires a model: the catalog names the day, and no write happens on it.
    - A process that stops between the commit of a write and the pass of its job loses the names it held in memory.

## Consequences

- A change reaches the stored row with the pass its write wakes: well below a second for a named row, measured for a change of the person's own settings.
- A client that changes a setting and reads the list in the same moment may still read the list from before; `computed_at` tells it, and the frame `org_models` follows once the job stored the new one.
- After a deploy and after a restore the list of a person is empty until the first pass over that person, and so is the list of a new member.
  The web client says that the list is being prepared while the answer names no time, and reads it again when the frame arrives.
  The agent tool says the same in words; it reads once and follows no stream.
- A changed reading, limit or device state reaches the rows that depend on it with the pass its write wakes; the frame then carries it to the open pages without a further wait.
- A row is written more often than once a minute where its accesses are read often; a row that says the same sends no frame.
- The table has one more column, `access_keys`: the access keys the computation read, identifiers only.
- During a rollout a hub process of the release before logs one error for each message `org_models_named` it receives and drops it; such a message is sent only by a process that runs no jobs.
- The frame is delivered to connected streams only, as every frame: a page that was not connected reads the list when its stream is back.
- An estimate, not a measurement: where a pair takes 25 ms, a pass over 40 pairs takes about 3 s with its pauses, so about 180 pairs are computed a minute.
  Above that number of pairs a row is renewed less often, and above about 900 a row would pass the five minutes; the constants then have to grow with the measured time of a pair.
  No test measures a pass at a volume like production's yet.
- A change the person made is found for five seconds after the row's time, so a change committed while the row was computed is not lost; the person's rows are computed by each pass in that time, and one pass follows 5.5 s after a pass that computed rows.
- The hub does not delete (E-66): the row of a person who left stays and is read by nobody.
- The table is derived: no export carries it, and the job's first passes fill it.

## Alternatives considered

- **Keep computing with the request**: E-101 forbids it.
- **Store the accesses per person and the models per organization apart and join them in the request**: the result for a picker depends on both, so the request would compute it again.
- **Write the row in the request that changes a setting**: the request would compute the lists of every organization of the person, and a release passes without any request, so a clock is needed anyway.
- **Answer an old row without a bound**: a list from before an outage of the job would stand as current.
- **Let the page read the list again by a timer while it has none**: E-105 allows a timer only as a safety net beside an event, and a bounded one ends while its line still promises the list.
- **Send a frame with every stored row**: every person would get one a minute per organization for a list that says the same.
- **Let a reading, a limit or a device state wait for the 60 s clock**: E-105 allows no event to arrive by an interval; before this change the request computed the list with no interval at all.
- **Compute every row when a reading or a limit arrives**: readings arrive all the time, so every row would be computed without end; the keys a row read name the few rows that depend on one.
- **Resolve an access key to its rows in the request that stores the fact**: that is a statement in a request path; the job's own statement finds the rows by the keys they keep.
- **Keep every named change in a table for the other processes**: one more write in each request that changes an access; every hub process runs the jobs and computes what its own writes name, and the bus tells the others where one does not.
- **Poll the rows for a passed `due_at` every few seconds**: the loop of the job waits until the earliest such time instead.
- **One job with a shorter spacing**: a pass over 40 pairs takes seconds and a named row would wait for it; a job of its own is never behind the pass over every row.
