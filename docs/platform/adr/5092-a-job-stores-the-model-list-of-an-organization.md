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
   The job `models.lists` alone writes it: a pass every 10 s, at most 40 pairs of an organization and a person per pass.
   Each pair is computed by the function that computed the answer before (`choice.org_models`), in a transaction that locks nothing, and stored in a short one of its own.
2. **The request reads one row.**
   It checks the right `org:member` and reads the row by its key.
   The answer is the stored row with one more field, `computed_at`.
   A row older than five minutes is not answered.
   Without a row the answer holds the person's stored default, no model, no withheld model and `computed_at` null; nothing is computed for it.
3. **A row is computed again when what it shows changed.**
   - The person's own settings and records: the request that changes them already keeps the change in `hub.access_pending` and sends the signal `access.pending`.
     The job reads those rows, so every hub process finds them, and the signal begins its next pass at once.
   - A record or its use, an entry of an organization's log or of the platform log, a new epoch of an owner: the signal `access.candidate_rows` names them.
     The job computes the rows of that organization or person again, or every row, and the signal begins its next pass at once.
     What the signal named lives in the memory of the process that received it.
   - The start of the hub: the catalog of a release and its switches are read at the start, so the first passes compute every row again.
   - Everything else, such as a reading, a limit or a device that went offline: every row is computed again after 60 s.
   A woken pass begins no sooner than 2 s after the one before, so a burst of changes is one pass.
4. **A state does not stay beyond its time.**
   The row keeps the earliest `until` its answer names, as `due_at`.
   The job computes the row again in the first pass after that time, before every row that is only old.
   So `quota_used_up` with a past `until`, or a deferral that has ended, stands for at most the interval of the job, and `computed_at` says from when the answer is.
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

## Consequences

- A shown list is up to about 70 s old while the job keeps up, a few seconds after a change of the person's own settings or records.
- A client that changes a setting and reads the list in the same moment may still read the list from before; `computed_at` tells it, and the frame `org_models` follows once the job stored the new one.
- After a deploy and after a restore the list of a person is empty until the first pass over that person, and so is the list of a new member.
  The web client says that the list is being prepared while the answer names no time, and reads it again when the frame arrives.
  The agent tool says the same in words; it reads once and follows no stream.
- A changed reading, limit or device state reaches a row with the pass after its 60 s, and a change a signal named in another hub process likewise; the frame then carries it to the open pages without a further wait.
- The frame is delivered to connected streams only, as every frame: a page that was not connected reads the list when its stream is back.
- An estimate, not a measurement: where a pair takes 25 ms, a pass over 40 pairs takes about 3 s with its pauses, so about 180 pairs are computed a minute.
  Above that number of pairs a row is renewed less often, and above about 900 a row would pass the five minutes; the constants then have to grow with the measured time of a pair.
  No test measures a pass at a volume like production's yet.
- A change the person made is found for five seconds after the row's time, so a change committed while the row was computed is not lost; the person's rows are computed by each pass in that time.
- Changes a signal names reach only the job of the process that received it; another process finds them after 60 s.
- The hub does not delete (E-66): the row of a person who left stays and is read by nobody.
- The table is derived: no export carries it, and the job's first passes fill it.

## Alternatives considered

- **Keep computing with the request**: E-101 forbids it.
- **Store the accesses per person and the models per organization apart and join them in the request**: the result for a picker depends on both, so the request would compute it again.
- **Write the row in the request that changes a setting**: the request would compute the lists of every organization of the person, and a release passes without any request, so a clock is needed anyway.
- **Answer an old row without a bound**: a list from before an outage of the job would stand as current.
- **Let the page read the list again by a timer while it has none**: E-105 allows a timer only as a safety net beside an event, and a bounded one ends while its line still promises the list.
- **Send a frame with every stored row**: every person would get one a minute per organization for a list that says the same.
