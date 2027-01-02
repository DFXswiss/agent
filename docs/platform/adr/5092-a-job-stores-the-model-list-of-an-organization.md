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
   A row older than five minutes is answered only while the jobs lived all the time since it was computed (decision 14).
   Without a row that is answered the answer holds the person's stored default, no model, no withheld model and `computed_at` null; nothing is computed for it.
3. **A row is computed again when the write that changes it is committed** (E-105), by the job `models.lists_named`.
   Every such write names the rows it concerns after its commit (`agent_hub.models.listnames.named`), in memory and without a statement, and wakes the job, whose pass begins at once; a burst of wakes is one pass every 0.2 s.
   - The person's own settings and records: the request keeps the change in `hub.access_pending` and sends the signal `access.pending`; the pass finds those rows in the database.
     A write of the own record that keeps nothing there (new words of the same login) and a write of the person's record for the central relay name the person.
   - An entry of an organization's log (a member, a device, a workgroup, a grant): the signal `access.candidate_rows` names the organization.
     A named organization also stands for every organization whose prepared candidate list holds a record it owns or a record of one of its members, because the verdict on a record is judged by the logs of its owner's organizations; the job's own statement finds them.
     It stands for every row of its own members, present and former, in whatever organization: the further records a person uses for the own sessions are shown in each of that person's organizations and judged by the logs of all of them.
     It stands as well for the rows the members of all of them have in a private organization, whose list reads the organizations an administrator serves.
   - A stored reading of a quota, a limit the hub makes from what a session's gateway observed, and a block an answered request ends: the outbox handler names the access key the fact is kept under.
     Each row keeps the access keys its computation read (`access_keys`, collected where the limits of an access are read), so exactly the rows that depend on the key are computed: the owner's for an own subscription, those of every organization whose pool holds the record for a further one.
     A device reports what a record needs under the record's ID, while the owner's row reads a primary record under the own key: for a named ID the job reads every key of that record by its primary key, so the owner's rows follow a login that ended or is back.
     A named key of an own subscription stands for every row of its owner, whatever the row keeps: a row whose own login gives way to an organization's subscription of the same account reads nothing under that key, and a measurement that names another account for the login is reported under it.
   - A device that goes online or offline, connects anew while online (its features and its runner version are stored then, signal `device.renewed`), is certified, decertified, paused or retired, and a DFX key that is issued or revoked: the signals of the device and the writers of the key name the device or the organization.
     So does a key wrap stored for a device (signal `wraps.stored`): only with the key of an organization's records a device opens its subscriptions, which decides whether a person's own login of the same account gives way there, and a platform device gets its wraps in a later request than the entry of the log that admits it.
     A device stands for the organizations it is or was a member of, and a platform device for every row.
   - A record or its use, a new epoch of an owner's key, an entry of the platform log and a central certificate may concern every organization: every row is computed again, by the job `models.lists`, woken at once (at least 2 s after its last pass).
     So are all rows after the start of the hub, which reads the configuration, the catalog of a release, its switches and the least runner version.
   - A write that announces its change through the effects of its transaction sends the signal `models.lists_changed` after the commit, which names a person, an organization or every row.
   - Decision 13 holds the table of every input with its write, its event and the rows it names.
4. **A state does not stay beyond its time.**
   The row keeps the earliest time its answer names, as `due_at`: an `until`, or 00:00 UTC of the day a model is retired (`retires`).
   The named job asks its loop for its next pass at the earliest such time of all rows (`agent_hub.jobs.next_pass`: one wait of the loop set to that moment, not a poll) and computes the row then.
   So `quota_used_up` with a past `until`, or a deferral that has ended, is replaced at that moment, and `computed_at` says from when the answer is.
   The loop waits from the end of a pass, so the pass asks for what is left of that time at its end, not at its beginning; a time that passed meanwhile is a pass at once.
   Both jobs store rows, and only the named job waits for a time: the earliest time a stored row names that no pass of the named job has taken yet is kept in the memory of the process, and a job that stores a row with an earlier one sets it.
   `models.lists` wakes the named job at the commit of such a row, before the pause and the pairs that follow in its pass; that holds for every such row, also for a second one of the same pass after the named job has computed the first.
   A pass of the named job forgets a known time that has come when it asks for what is due, and sets it anew from the stored rows when it ends; the loop keeps a wake during a pass.
   No pause of the named job goes past the known time (decision 15).
5. **A choice is never decided from the stored list.**
   `PUT /v1/tasks/{task}/model` and the creation of a task read the catalog, the pin and the accesses themselves, as before.
   A model the stored list still calls selectable and the data no longer allows is refused there.
6. **Nothing of the list changes.**
   Every field of the answer is as before, with `unpinned`, with the result of a model of the family `openrouter` judged by DFX access alone, and with the switch `multi_agent` on and off.
   No feature switch guards the change.
7. **A stored list reaches the open pages as an event** (E-105).
   After the commit of a row the job sends the frame `org_models` of `GET /v1/stream` to the user channel of the row's person, with the organization and the time of the computation and no model.
   It sends it when the row is the person's first of the organization, says something else than the row before, or follows a row that was not answered; the statement that stores the row reads the one before by its key and compares.
   Whether the row before was answered is judged at the hub clock of the write and five seconds ahead of it, never at the beginning of the pass.
   A row that stopped being answered while the pass ran was an empty list to a request, and a request takes its time before it reads, so its page waits for the frame also when the list says the same.
   A row computed again with the same content sends nothing, so the 60 s are no frame a minute.
   Every view that shows the list reads it again on that frame and after a reconnect of its stream; no timer reads it.
8. **A stored model is never replaced while the list is not there.**
   While the answer names no time, a picker keeps showing the model that is stored or preset, by its ID, and the form "New task" sends the model of the workgroup's default agent as it is: the hub decides from the data itself and refuses what is not allowed.
9. **A pass that is behind says so.**
   A pass that took as many pairs as it may, in which a pair failed, or that found a row that was answered to nobody (decision 14) writes one log line, `models.lists_behind`, with the number of such rows and the age of the oldest; the last two cases as a warning.
10. **The 60 s clock is a safety net that logs what it finds** (E-105 point 6).
    The job `models.lists` also runs every 60 s and computes every row older than that, with a share of every pass for a missing row (decision 16).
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
13. **Every input of a stored list has its event; one has none of its own, and an event can be lost with its process**, stated as E-105 point 7 asks.
    The table names everything `choice.org_models` and the functions it calls read, built from the code line by line: the write or moment that changes the input, the event that wakes the job, and the rows the event names.
    "Named after the commit" is a call of `listnames.named` in the request or the handler, which tells the other hub processes over the bus where the process runs no jobs (decision 11).

    | Input | Changed by | Event | Rows |
    | --- | --- | --- | --- |
    | Settings of the person (`hub.user_settings`: kind of access, default model, both fallbacks) | `PUT /v1/me/settings` | signal `access.pending`, kept in `hub.access_pending` | the person's |
    | Own primary record of the person and the state of its login (`hub.credential`, an open renewal) | `PUT` and `DELETE /v1/me/credentials/{kind}`, the put of a device, the item of a transfer | signal `access.pending`; for new words of the same login the signal `models.lists_changed` | the person's |
    | Further subscriptions and records of an organization with their use (`hub.credential`, `hub.subscription_use`) | `PUT` and `DELETE /v1/subscriptions/{id}`, the put of a device, the item of a transfer, the removal of an unfinished one | signal `access.candidate_rows` (record) or `models.lists_changed` | every row |
    | Epoch of an owner's key and the verdict on the records under it (`hub.scope_epoch`) | the rotation of a person's or an organization's key and its finish | signal `access.candidate_rows` (owner); the finish names after the commit | every row |
    | Projection of an organization's log: members, workgroups, their devices, grants, epoch | every entry of the log | signal `access.candidate_rows` (organization) | the organization's, every row of its members, those of organizations that show a record of it or of them |
    | The same, read by an administrator's private organization for the organizations it is served for | every entry of the log | signal `access.candidate_rows` (organization) | the private rows of the members of all organizations the line above names |
    | Account a subscription record names (`hub.subscription_account`), by which an own login gives way to a duplicate | an upload of the own login; a measurement in the outbox item `quota`; a new version of the record | signal `access.pending`; the handler names the key; the events of the record | the person's; the owner's and those that read a key of the record; every row |
    | Projection of the platform log: devices, certification, operator role, platform fields of an organization | `POST /v1/platform/log` | signals `access.candidate_rows` (platform), `device.certified`, `device.decertified` | every row |
    | Central certificate (`hub.central_certificate`) | `POST /v1/platform/central` | named after the commit | every row |
    | Features and runner version of a device (`hub.device`) | the connection of a device, which alone stores them | signal `device.presence` (first connection) or `device.renewed` (while online) | the device's organizations; every row for a platform device |
    | Presence of a device (`hub.device_presence`) | connection, disconnection, the end the presence job sets | signal `device.presence` | the device's organizations; every row for a platform device |
    | A device that is retired | the entry of the log | signal `device.retired` | the device's organizations |
    | Key wrap of an organization's record key for a device (`hub.key_wrap`), by which the device opens its subscriptions | `POST /v1/wraps` and `POST /v1/device/wraps` | signal `wraps.stored` | the device's organizations and their members' private ones; every row for a platform device |
    | DFX key (`hub.dfx_key`) | the issue and the revocation of a key | the outbox handler of the issue and the pass over the keys name after the commit | the organization's; the device's organizations |
    | Readings of a quota and what a subscription needs (the quota tables and `hub.subscription_need`) | the outbox item `quota`; the removal of a need gone stale | the handler names the key or the record's ID, which the job resolves; signal `access.candidate_rows` (record) | those that read a key of the record; every row |
    | Limits of an access: blocked, used up, deferred (`hub.access_limit`) | the outbox items `access_observation` and `usage`, a reading | the handler names the access key | those that read the key |
    | Record of the person for the central relay (`hub.central_credential`) | `PUT` and `DELETE /v1/me/model-credentials/{kind}`, the put of a device | named after the commit | the person's |
    | Clock: the `until` of a used-up quota, a limit or a deferral, and the day a model is retired | the passing of time | the timer of the named job at the earliest `due_at` | the row that names the time |
    | Clock: the online window of a device's last heartbeat | the passing of time | none of its own (exception 1) | the device's organizations |
    | Configuration, catalog, switches, models of a family, least runner version | a deploy | the start of the hub | every row |

    Read by nothing the list computes, and so no input: a refusal of the runner of one device and a refused model (kinds of `hub.access_limit` the list does not read), a failed or unopened reading, the pause of a device (its signal is followed all the same), the records uploaded for a rotation before its finish.
    The one source without an event of its own and the one way an event is lost, each with its reason and what bounds the delay:
    - The silence of a device: a device that stops sending counts as offline once its last heartbeat is older than the online window; that is the passing of time alone, it names no moment a row could keep, and nothing is written.
      The existing job of the presence ends such a connection within its interval of 5 s and sends `device.presence`, which the lists follow at once; the delay is bounded by those 5 s and one pass.
    - A lost event, not a source without one: a process that stops between the commit of a write and the pass of its job loses the names it held in memory, because a name is kept by no statement in the request (E-101).
      The write had its event; the safety net of another process finds the row after its 60 s and logs it as a missed event (`models.lists_event_missed`), and the next start of the stopped process computes every row, so the delay is bounded by 60 s and one pass.
14. **A list is there while the jobs live, whatever the age of its row** (amendment of 2027-01-02, after a finding of the second review of #5092).
    How many rows the job `models.lists` computes in five minutes depends on the number of pairs, its pauses and the time of a pair: with a pause of 50 ms one worker gets through at most 6,000 pairs in that time, before any computation.
    The age of a row therefore says nothing about an outage once a hub has more pairs, and a row answered by its age alone would be an empty list without any event.
    The job keeps one mark instead, the one row of `hub.org_model_list_alive` (migration `20270102023127_org_model_list_alive`): in every pass, once it has read its pairs and what they share (decision 16), and within a long pass once a minute, it stores the hub clock as `alive_at`.
    `since` is the time from which that mark was never older than five minutes; a pass that finds it older sets `since` to its own time.
    The request answers a row younger than five minutes as before, and an older one while the mark is younger than five minutes and the row is not from before `since`: the jobs lived all the time since it was computed, so every change had its event and the safety net looked for what no event named.
    After an outage of the jobs longer than five minutes the rows from before it are answered to nobody until they are computed again, as before.
    The first mark of a hub sets `since` five minutes before its own time, so exactly the rows the age answered until then stay answered.
    The frame of decision 7 judges a row by the rule of the request, with decision 16; the log line of decision 9 judges it by its age and the mark.
15. **The named job never pauses past work that is known, and what it takes is a batch of its own** (amendment of 2027-01-02, after findings of the same review and of the reviews of #5584).
    One rule holds for every pause of the named job: it ends at the earliest time a stored row names (decision 4), and after it the job looks whether rows were named, a change of a person was kept or that time has come.
    A pass works in rounds: a round takes what was named, asks for what is due and computes it, and it ends after the pair during whose pause such work arrived; the next round of the same pass begins at once with that work in front.
    So a new name, a kept change and a time that has come each wait for one pair, whatever the pass was doing, and not for the up to 40 pairs and pauses of a pass.
    The cases this one rule holds: a near time the sweep stores during one of its passes; two such times in one pass of the sweep; a time that arrives while the named job pauses; an organization named while a batch is in flight; a steady stream of names; and that finished work is never computed again.
    What a round takes is a batch of its own, with the time it was taken at, and it never grows or joins another one: a row the job computed is not due again because other names arrived, and every batch ends with the round that finds no more of it.
    The number of batches has no bound that would merge two of them; what waits behind the oldest batch is bounded as the names nobody took are, and beyond 10,000 names every row is asked for instead.
    The order of a round: first the rows whose time has come and the kept changes, then the batches from the newest to the older ones, each with half of the pairs the pass may still take, and one of every 4 pairs the job computes is of the oldest batch.
    What was named last is therefore computed next, and the oldest batch goes on under a steady stream of names until it is through and the next one is the oldest.
    A round asks with one statement for the urgent pairs and one per batch, for at most 4 batches: the 3 newest and the oldest; a batch between them waits until newer ones are through or it is the oldest.
    A pair a pass stored is not computed again by the same pass for a kept change its row already holds: only when the time its stored row names has come, when a further change is kept, or by the pass that follows the margin of such a change.
    That time is read from the row as it is stored when the round asks, so a nearer time the sweep stored for the pair meanwhile is computed by the running pass as well.
    The sweep keeps its pause after each pair and ends no pass early: where the runner has a single thread for both jobs, a pass of the sweep still holds up the named job for its up to 40 pairs, which this decision does not change.
16. **A stored row is answered only while it is valid for its pair and the current membership** (amendment of 2027-01-02, after findings of the review of #5584; migration `20270102073147_org_model_list_valid`).
    The mark of decision 14 says that the jobs live; it says nothing about one pair, so a row carries two facts of its own and one rule reads them (`agent_hub.models.lists.ANSWERED`), for the request, the frame of decision 7 and the order of the sweep.
    `joined_seq` is the membership the row was computed for: the job reads `hub.org_member.joined_seq` of the pair before it reads anything of the list, in the same transaction, and stores the row with it.
    The request answers a row only to the membership the pair has now, read by its primary key in the statement that reads the row.
    A person who joins an organization again has a new membership there, so the row of the earlier one is answered no more; the entry of the log names the organization, and the named job computes the pair for the new membership.
    A computation that began in an earlier membership stores its row for that one, and a row of an earlier membership always gives way to one of a later.
    `failed_at` is the time at which a computation of the pair began that failed.
    A row with it is answered by its age alone, so it runs out five minutes after its own computation however long the failure lasts, as every row did before decision 14; the row of a computation that began after the failure clears it.
    The job that finds the failure stores it on the row at once; where that write fails as well, the failure stays owed in the memory of the process, and the sweep stores it before it renews its mark or does not renew it.
    The sweep computes a pair without a row that stands - none, one of an earlier membership, or one with a failed computation since - in its own share of every pass, after the minute a failed pair is left out.
    A job leaves out at most 1,200 pairs at a time (`agent_hub.models.lists.MOST_LEFT_OUT`, as many as its pauses allow it to compute in that minute); beyond that number the pair that failed longest ago is left out no more and is due again, as its row says that a computation failed.
    The statements that find the pairs (`DUE`, `NAMED`) read the pairs that are left out once into a set and look every member up in it, so their time does not grow with that number times the members, also as a prepared statement of a connection whose plan holds no values (amendment of 2027-01-02, #5887).
    The columns are nullable and no stored row is rewritten: a row from before the migration names no membership and is answered to nobody until it is computed again, which the sweep does in the share of the pairs without a list.
    The memory of what is owed is kept per hub process.
    The mark vouches only for what a pass established: the sweep renews it after the reads every pair depends on, its pairs and what they share, and not at the beginning of the pass as decision 14 first said.
    The text of migration `20270102023127_org_model_list_alive` still names the beginning of every pass; this decision says when the mark is written.
    A pass that fails before it could judge its pairs renews nothing, so while passes keep failing every row runs out by its own age after five minutes, and the first pass that succeeds begins the mark anew.
    The named job writes no mark.
    A frame that fails after the commit of a row is logged (`models.lists_unannounced`) and is no failed computation of that row.
    Success and failure are ordered by the time their attempt began, never by the order of their commits: `failed_at` is the time the failed attempt began, a stored row clears it only when its own computation began later, and a failure is not set on a row whose computation began after it; at the same time the failure stands.
    A failure of a pair without a row is kept as a row that carries it alone: `listed` and `computed_at` are null there, the row holds no list, is answered to nobody and counts as a pair without a row wherever the jobs look for one, and the first stored computation of the pair fills it.
    This form was chosen over a table of its own because one statement by the primary key then reads and orders both facts of a pair.
    What is due for the sweep is of three kinds, and each has its share of a pass whatever the number of the others: the pairs without a list or with one of an earlier membership, the pairs whose computation failed, and the pairs whose row stands and is due, first every row while all are asked for and then the old ones.
    The sweep takes them in turns, one of each kind, so each kind has a third of the pass and what one does not use goes to the others; within a kind the oldest comes first, among the failed pairs the one whose failure is the oldest.
    A pair without a list and a row that stands and is due are therefore computed within a bounded number of passes, the place of the pair among its kind at a third of a pass each, also where more pairs keep failing than many passes hold, and the retries go on in their own share.
    The rule of the mark and this order are one rule: the mark vouches for the rows that stand, so a pass renews it after the reads every pair depends on and only when its pairs hold such rows wherever one is due, which the order gives to every pass of at least three pairs.
    A pass that reaches no such row although one is due renews nothing, as a pass that fails before it could judge its pairs.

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
  Above that number of pairs a row is renewed less often, and above about 900 a row passes the five minutes.
  Such a row stays answered while the jobs live (decision 14); what grows with the pairs is the time until the safety net finds a change no event named, and the time until every row is computed again after a start of the hub or an outage.
  A test at the volume of 40,904 pairs runs the sweep for ten minutes on a clock that counts its pauses and its measured work, and finds every list answered although most rows are older than five minutes (`test_every_list_stays_answered_while_the_sweep_works_through_the_volume_with_its_pauses`).
  After an outage longer than five minutes at that volume the last row is answered again only when the sweep has computed all of them, about 40 minutes with one worker; a list is empty meanwhile and the frame follows its row.
- Measured at a volume of 40,904 pairs in a test VM (`tests/platform/hub/models/test_model_lists_timing.py`): a pass over 40 pairs takes 0.5 to 0.75 s of work and 2 s of pauses, so a pair takes about 15 ms there.
  After an entry of the log of an organization of 300 people who are each in three organizations, the last of 960 rows follows after 24 passes, 13.4 to 13.8 s of work and 48 s of pauses.
- The reads of the pairs (`DUE`, `NAMED`) take every active human member and every stored row in each call: 64.6 ms and 69.0 ms at that volume (rows `WORK models.lists` and `WORK models.lists_named`), growing with the members of the hub.
  The upsert of a failed pair (`FAILED`) takes 0.7 to 1.8 ms there, as the insert of a row and as the update of one.
  While a job leaves out its 1,200 pairs and 3,600 rows say that a computation failed, `DUE` with every row asked for takes 49.4 to 354.6 ms and `NAMED` 17.7 to 80.3 ms there over two measurements, within the maximum whether the statement is planned with the values of a call or for any values (#5887; rows `WORK models.lists` 64.6 ms and `WORK models.lists_named` 69.0 ms).
  The earliest time a row names and the organizations that show a record of a named one are read by the indexes of migration `20270101235528_model_list_indexes`.
- A change the person made is found for five seconds after the row's time, so a change committed while the row was computed is not lost; the person's rows are computed by each pass in that time, and one pass follows 5.5 s after a pass that computed rows.
- The hub does not delete (E-66): the row of a person who left stays and is read by nobody, also after that person joined again (decision 16).
- The table has two more columns, `joined_seq` and `failed_at` (decision 16); a pair is computed with one more read, of its membership by the primary key.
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
