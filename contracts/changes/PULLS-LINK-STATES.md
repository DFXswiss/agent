# PULLS-LINK-STATES – one definition of open for the linked pull requests, stored states and figures

The owner's order of 2026-12-29: the page "Pull Requests" is a correct overview, every figure says exactly what its label says and leads to a list that shows exactly the rows it counts.
It carries out KONZEPT E-101 for the links of a workgroup: a background job works out every state, age class and figure and stores it, and a request selects and sorts stored rows.
PULLS-OVERVIEW-FIGURES.md does the same for the organization's lists over the core repositories; both use the same words for the age class.

There is no new feature switch; `pulls_one_page` and `pulls_age_filter` stay as they are.

## Words

- `open`: the hub holds the pull request of the link as open, in a row of its reader (`hub.core_pull`) or in its own read of a named pull request (`hub.pr_link_pull`).
  The row of the reader decides while the reader holds the pull request current; else the newest evidence of the two does, whichever it is from.
  An own read of a state older than GitHub's last change the reader's row holds, as a late delivery brings it, is no evidence.
  An end is final against older or equally old evidence, so only a later read as open opens the pull request again; a merge is final against any, whichever source holds it.
  A failed read is no evidence: it takes nothing from an end read before it, which counts on with the time of its own read, while an open state read before it says nothing any more.
  The hub does not store such a close on the link's conflict watch before a read succeeds again, because the pull request may have been opened again.
  Neither is an open row of a repository the reader does not keep: one no longer listed, or one GitHub does not let the hub read.
  A short failure of the reader leaves an open row as it is until the hub's own read says a later end.
- `ended`: the hub holds it as merged or closed, or a device reported its end, by the link's outcome or by the kept state of its conflict watch.
  A merge is final whoever says it: also one the conflict watch kept for a link whose outcome a device reported as `closed`.
- `unknown`: neither; the hub never read the pull request or cannot read it.
  An unknown link is in no open figure and in no open list.
- Several links of one pull request (PR-LINK-SAME.md): it goes on while one of its links does, and a link reported closed beside that one has ended for itself.
  The lists and figures of the workgroup hold the pull request once by the link that goes on, and the list of a task shows each of its links with its own state.
- The pull request of several links marked as one: the one the hub's own records tie any of them to, and only where none is tied the one their names in the clear say.
- Age: the time since GitHub opened the pull request, for a link whose opening the hub does not hold the time since the link was made.
- Age class: the largest bound the pull request is open for longer than, `24h`, `3d` or `7d`; null within the first 24 hours.
  The filter `age=24h` holds the classes `24h`, `3d` and `7d`.
- Counted link: of several links of one pull request the one that stands for it (PR-LINK-SAME.md); the lists of a workgroup and every figure hold it alone.

## What differs from the rules of before

The lists of before held a link as open while it had no outcome and no kept watch state `merged` or `closed`, and of several links of one pull request the workgroup's list held one that had not ended, the watched one first, then the newest, and none once one of them was merged.
These rules hold on, for the state of each link and for the counted link, with exactly these five differences:

1. A merge ends every link of its pull request, whoever says it: a link beside a merged one leaves the open list of its task as well, and so does one whose merge only the hub holds.
2. A pull request the hub holds as closed ends every link of it.
   The hub holds it as closed when its reader's row says so while the reader holds it current, else when the newest evidence of that row and of its own read of the named pull request does, of the same moment the end (**Words**).
   So a close only the own read saw while the reader fails ends the link, although the reader's older row still says open.
3. A pull request whose links are all closed, and none merged, is open again with all its links once the hub read it as open strictly after the newest of these closes.
   Each link counts by the newest of its outcome and its kept watch state; a read of the same moment, or one whose time is not known, opens nothing.
   Before, only the kept `closed` of a closed task's link without an outcome went back to `checking`; every other link stayed ended until a device reported it as open.
4. A link that has not ended is open only while the hub holds its pull request as open, else it is `unknown` with the reason.
5. What the hub holds of another pull request, found by the name of one of several links marked as one, says nothing of theirs.
   An end the conflict watch keeps for that link ends the link alone, for the hub may have stored it by that name, and the time of such a close counts for no other link; what a device reported as the link's outcome holds for all of them as before.
   Where the hub's own records tie the links to different pull requests, or without a tie their names say different ones, the links have ended only once each of these has, and they are open while one of them is.
   A close the conflict watch keeps for a link of one of these counts among the closes of that pull request alone, and it ends the link for itself only beside a link that goes on, as a reported close does.
   So links that are all closed are open again, all of them, once one of these pull requests was read as open after its own closes.
   On the conflict watch of a closed task's link the hub then stores no end, and `checking` again once the pull request that row names and the hub's record ties to the task is open.
   By a name the hub stores an end on the conflict watch only where it says the pull request the links are, and none while it is not known which one that is.
   One end does not follow from this rule: the one stored by a name while nothing tied any of the links.
   When a tie to another pull request follows later, no job takes it back.
   A member's corrected name takes back the ends the old name put on the other links, except on one tied to a pull request or named as a third one.
   Where another writer holds the watch row of such a link at that moment, a later pass of the job takes the end back, unless that writer stored a state of its own or the hub restarted in between.
   A corrected name never removes the pull request a device's watch named where the hub's own record ties that one to the link's task.

`tests/platform/hub/contexts/test_pr_link_states_table.py` compares the combinations of these facts, both sources of the hub together, with the rules of before and these five differences.
For one link it takes every order of the times, for two links every order of up to four times.
Of two links with more times, and of two links that each say for themselves which pull request they are, it takes a sample of the orders that changes from case to case.

## Queries of `GET /v1/workgroups/{wg}/pr-links`

| Query | With | Values |
|---|---|---|
| `state` | – | `open`, `obligation`, new `unknown` |
| `reason` (new) | `state=unknown` | `not_core`, `not_tied`, `not_read_yet`, `read_failed` |
| `person`, `age` | every `state`, without `task` | as before, now also with `unknown` |
| `sort` | every `state`, without `task` | `newest` (default), `oldest`; `need` with `open` only |
| `kept`, `auto`, `people` | `state=open`, without `task` | as before |
| `total` | every list; answered as **Total** below says | `true` |

Any other combination is `400 request_invalid` at the name of the parameter.

- `state=open` holds only links whose stored state is `open`.
- The default order of every list with `state` and without `task` is newest first by `opened_at`, the order of the organization's list; the cursor is one of this order.
- A list without `state`, and a task's list, keep their order by the link's `created_at`.
- In a list with `state` and without `task` the `created_at` of a row equals its `opened_at`, as the open list already answered the age of the pull request there.

## Rows

Each field is present in every row of the route and in the read of one link (`GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`), and absent from an older hub.

- `state`: `open`, `ended` or `unknown`.
- `state_reason`: null while `open`; `merged` or `closed` while `ended`; while `unknown` one of
  - `not_core`: the hub does not read the repository of the pull request;
  - `not_tied`: no device and no member named the pull request of the link to the hub, or only the conflict watch of a device did and no record of the hub ties that pull request to the link's task;
  - `not_read_yet`: the hub reads the repository, and holds no row of the pull request yet;
  - `read_failed`: the hub tried to read the pull request and could not.
- `opened_at`: time, the start of the age.
- `opened_known`: boolean, true while `opened_at` is the time GitHub opened the pull request, false while it is the time a link of it was made.
  So a client says "opened" only where that is true, and "linked" else.
- `age`: `24h`, `3d`, `7d` or null, the age class.
- `stale` stays: true exactly while `state` is `open` and `age` is not null; it is stored as well.
- `watch.state` stays the kept state of the conflict watch, also `conflict` for a link that ended; a client shows it for an open link only.
- `watch`, `untold`, `auto_merge` and `obligation` keep their form and are stored too, read in the same moment as the state and the figures: a row never shows another conflict, `untold` or auto-merge than the one its filter and figure count.
  Only the exceptions of `waiting` (**Figures** below) show `waiting` and are not counted.

`person_id` (PR-STALE-BY-PERSON.md) is the stored responsible person in every list, the one the filter `person` and the figures per person use.

A link a device made within the last seconds has no stored state yet: it is answered as `unknown` with `not_tied`, its `watch`, `untold` and `obligation` are null and `auto_merge` and `person_id` are absent, as the contract of the row allows.
No list of a workgroup with `state` and no figure holds it; a task's list with `state=unknown` does, since it holds each link of the task and not the counted ones alone.

## Figures

`counts` stands on the first page of `state=open` without `task`, for the `person` and `age` of the request, whatever `kept`, `auto` and `sort`.

- `open`: the open ones.
- `conflict`: the open ones with a kept conflict.
- `untold`: the open ones past the bound of ADR-608: a conflict no session was told of, or no state read for 15 minutes.
- `waiting`: the open ones whose auto-merge waits and that the hub can act on.
  The hub ties the link to a pull request of a coordinated repository, holds a reason for the waiting, and the auto-merge of the workgroup is on with a usable merge account.
  A link that waits with `not_core`, `not_tied`, `not_read_yet`, `workgroup_off` or `no_merge_account` is not in it, although its row still shows `auto_merge.state` as `waiting` with that reason.
- `stale`: the open ones with an age class, so those older than 24 hours; with `age` it equals `open`.
- `unknown` (new): integer, the unknown ones.
- `unknown_reasons` (new): an object with every reason above as a key and an integer; they add up to `unknown`.
- `obligation` (new): integer, the links whose merge left an obligation open.

Each figure is the `total` of the list with its filter: `kept=conflict`, `kept=untold`, `auto=waiting`, `age=24h`, `state=unknown`, `state=unknown&reason=...`, `state=obligation`.

`stale_people`, `open_people`, `stale_people_total` and `open_people_total` keep their form and are stored figures as well, the two totals also for a `person` (0 or 1 there).

## Total

`total` is an integer on the first page of a request with `total`: the stored figure with exactly the filters of the request.
Where none is stored the field is absent, never null: a web client of before this change, still open in a tab, takes a null `total` for an answer it cannot read, and an absent one for a list without a number.
A figure is stored for the workgroup and for each responsible person, each with every age (none, `24h`, `3d`, `7d`), for

- `state=open`, alone or with one value of `kept` or of `auto`;
- `state=unknown`, alone or with one `reason`;
- `state=obligation`.

The list of a task without `state` has a stored total of its own: the task's links and the links of closed tasks it is the watching task of.
Both read the stored watching task, so a link another task watches now moves between the two lists together with their totals, with the next pass.
A link a device made counts in it after the next pass, some seconds later, so until then a page may hold a link more than the total; a client never shows fewer than it loaded.
It is absent for a task no pass has counted yet, as for one that never had a link.
A task of another workgroup than the one of the path answers as a task that does not exist: no rows and no `total`, whatever is stored for it.

Every other list answers without it: `kept` together with `auto`, a task's list with `state` and the list of every link.
A client shows that there is more, never the number of the rows it loaded as the number of all.
A page without a total goes on by `next_cursor`.
The bound of 10,001 is gone for the stored figures: they are exact.

## Order of the releases

Every change of a field is additive, so a client of before reads every answer: hub and web ship in one hub image and one release, and an open tab keeps the web client of before until it is loaded again.

## Hub

- The states, the figures and the job are those of `agent_hub.contexts.linkstates`; the job works out every link that has not ended and writes only what changed.
- A changed input of a link that has not ended shows after the next pass of the job, and so does a closed pull request that was opened again.
  PULLS-LINKS-FRAME.md, "What begins a pass", names the events that begin this pass at once; every other input follows at the pass of the interval.
  What else changes of an ended link without a member's request (its kept watch state, the person of its task) follows within the job's walk over the ended links, 1,000 of them a minute at most.
- The rows and the figures of one answer agree: whoever writes the one writes the other in the same transaction.
- A member's change shows at once: a link made or removed, its assigned person, links marked same, a named pull request and an auto-merge setting store the states of the pull requests they touch, the figures and the task's total before they are answered.
  When a removed link stood for its pull request, one of the links left does from then on.
  One request does this for about 10 links; what a request names beyond them follows in the pass it wakes.
- Every end a device reports ends the pull request in the lists and figures before the report is answered, unless another link of it goes on or its links say different pull requests (next point); the rest of an ended row (what it shows besides, its task and the task's total) follows in the pass the report wakes, which is asked for exactly these links.
- Of the links a device reports as closed beside one that goes on, as ended while a kept watch state would end the others and the links say different pull requests, or as opened again, about 10 of a workgroup take their state before the report is answered.
  This holds for such a pull request also when the reported link was stored as ended before by the kept state of its own watch.
  The others of the same report, which may name 50 links, keep the state of before until the pass the report wakes, which works out exactly these, usually below a second later.
- A named pull request, a link's auto-merge setting and a device's report store the states right after their own commit.
  When another writer of the workgroup's figures is busy for longer than 30 ms, or a report names more workgroups than that time reaches, they are answered without, and the pass they wake stores the states of every link they named.
- Two links marked as one pull request while a pass runs count once: the pass leaves a pull request whose links changed since it planned its work, and the next one takes it.
- The auto-merge switch of a workgroup and its merge account change the shown auto-merge, its filter and the figures of the 500 newest links that go on in their own transaction, and of any more in the pass the change wakes.
- What the conflict watch of a device reports (a conflict, its end, who was told, an auto-merge attempt) stands in the lists and figures after the next pass, which such a report wakes.
  The live frame `pr_watch` is sent at once with the new state, so for that moment, usually below a second, a list may still answer the state of before; once the pass has stored the new one, the frame `pr_links` says so (PULLS-LINKS-FRAME.md).
- A changed person of a task, a task closed or opened again and a merge obligation opened or settled show on the links that have not ended or owe an obligation after the pass this change begins at once.
- Before the hub serves its first request after the deployment, a job works out every link of before; when it cannot, the hub does not start.

## Clients

- The web client of this change shows a `total` as the exact number it is (its bound of 10,000 is gone), says "more" without a number in the head of a task whose list has no total, and shows no new field; the page is rebuilt on them by a pull request of its own.
- `agent-platform pr list` prints the stored state and its reason; `pr list --unknown` against an older hub lists nothing and says why in its field `unknown`.

## Fixtures

- `workgroup-pr-links.request`: `valid/unknown.json`, `invalid/reason-merged.json`.
- `workgroup-pr-links.response`: `valid/states.json`, `valid/total-not-stored.json`, `invalid/state-merged.json`, `invalid/total-null.json`, `invalid/unknown-reasons-partial.json`.
- `workgroup-pr-link.response`: `valid/state.json`, `invalid/age-one-day.json`.
