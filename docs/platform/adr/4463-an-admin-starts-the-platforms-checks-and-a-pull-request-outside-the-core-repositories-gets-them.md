# ADR-4463: An admin starts the platform's checks, and a pull request outside the core repositories gets them

Status: Accepted (2026-12-30), under rule [E-102](../KONZEPT.md#e-102): the platform is never stricter than GitHub for merges and comparable actions.
It amends [ADR-889](889-one-ci-start-rule.md) (who starts the platform's checks, and of which pull request) and [ADR-902](902-no-ci-before-review-1.md) (an admin's explicit start passes over a missing Review 1).
It amends [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) in the same point, [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) ("Ready, checks and comparable actions") and [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md) section 4.
It carries out what [ADR-4405](4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md) left open.

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-59](../KONZEPT.md#e-59), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: `pr ci-start` works for every pull request the hub keeps, for an admin in every workgroup and past a missing Review 1.
  Every refusal names what to do next.

(Numbered after its pull request, `adr/README.md`.)

## Context

On 2026-12-28 an administrator could not start the checks of a pull request in a repository the organization does not list, whose head lay in a fork.
The hub kept it, because a task had created it through the platform.

| Refusal | Where | Cause |
| --- | --- | --- |
| `ci_start_not_kept` | `src/agent_platform/cistart.py`, `_workgroup` | the command looked for a core pull request alone |
| `404 not_found` with `--wg` | `src/agent_hub/cistart/store.py`, `PULL` | the hub read `hub.core_repo` and `hub.core_pull` alone |
| `403 forbidden` with `--wg` | the same file, `create` | the right was write access in that workgroup, whoever asked |
| `409 review1_missing` | the same function | the rule had no way past it for an admin |
| `403 mode_needs_instruction` | `src/agent_hub/cistart/store.py` | right for a session, but it named no way |

What such a start can start: the checks of the base's `.agent/ci.json`, by the platform's CI controller of a device of the workgroup.
A controller serves only the repositories of its own configuration, and only pull requests a session of the platform created or a release rule names.
A head in a fork is no obstacle, because the controller attributes the pull request by the session that created it.
The hub does not know which repositories a controller serves.

## Decision

### Outside the core repositories

1. The hub judges a start by the row it keeps of the pull request (`hub.pull_record_pull`): state, head, and the Review 1 record that decides for that head.
   A repository the organization lists is judged by its core rows alone, as before.
2. The start is given in the workgroup that bears the checks.
   That is the one whose session created the pull request, as the creating device named it (`hub.pr_link_pull`, `hub.pr_involvement`).
   A name a member gave by hand proves no creation.
   Where the hub knows no creation it takes the workgroup of the row's task, so a member always has one to name.
   That is a guess: the controller may charge the run to another workgroup, and then neither a start there nor one in the guessed workgroup would run.
   So while no creation is known, an admin of the organization gives the start in the workgroup they name, and the controller compares it like every start there.
   That start is stored as given by the role alone (`by_admin`), also where the admin writes in that workgroup, so it is no duplicate for the start of the workgroup that bears the checks.
   For an admin who writes in the workgroup they name, an ordinary start the role alone gave in another workgroup is no duplicate either, since that workgroup may not bear the checks; an ordinary one in the same workgroup is the repetition and a duplicate.
   An open start past the review rule is no repetition of that admin's ordinary start, also in the same workgroup, as for every start with write rights; past the rule itself, every open start past the rule of the head is a duplicate, of any workgroup.
   A session's operation never does, and a known creation decides for an admin as for everybody.
3. The device reads such a start in a list of its own (`poll_only`) with its workgroup.
   The controller compares it with the one that bears the head's run and ends another one `other_workgroup`, whoever gave the start.
   The hub only believes to know the bearing workgroup there, so an admin's start is compared like a member's.
   The same list holds the starts an admin gave in a workgroup of a listed repository without a write grant in it (`by_admin`).
   There the hub knows the workgroup itself, as for every member's start, so the controller compares nothing.
   A rerun among them is compared all the same, like every rerun: it counts only from the workgroup that bears the head's run and ends `other_workgroup` from another one.
   Each entry says which of the two it is (`outside`), and `by_admin` is false for every start outside.
   Without the word the controller compares, so the unknown case fails closed.
   It ends the start `not_from_session` when no session of the platform created the pull request, because nobody bears its checks then.
4. A controller that does not serve the repository reports `repository_not_served` on its next poll.
   That ends nothing, because another controller may serve it.
   The start reads `unserved` from then on, and the command names the repository's own GitHub workflows as the way.

### An admin of the organization

5. An admin starts checks in every workgroup of the organization that is not archived, without a grant in it.
   The hub decides it from its own rows at the write (`agent_hub.orgs.rights`), and the audit marks such a start (`by_admin`) with the workgroup.
6. `past_review` (`pr ci-start --past-review`) starts the named checks of a head whose Review 1 is missing.
   Only an admin gives it, by themselves or by their local agent or hosted orchestrator, which act for them ([ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md), [ADR-1822](1822-an-authorized-agent-tells-the-hub-to-merge-now.md)).
   A session of a task never does.
7. The audit names who passed over which rule (`passed_over`), and the start it points to names the pull request, the head and the checks.
   Where the Review 1 is there, nothing is passed over and the start is an ordinary one.
8. The bypass covers this one rule.
   The pull request is open and the head is the one the hub keeps, for an admin as for everybody.
   A start of another head is refused `not_the_head` and stored in no form, because nobody could judge that head.
9. The bypass ends with the checks it starts.
   The review stays missing for Ready, the merge, the automatic merge, the light checks that start by themselves and every later order.

### The controller

10. An admin's start releases exactly the checks it orders, each once, under one key.
    The release belongs to the head, the definition and the bearing workgroup it was given for, and ends when one of them changes.
    A check that waits already takes the release when its run begins, whether or not the poll has applied the start by then.
    A retry of the platform, a rerun and any other start of the same check wait for the Review 1 again.
    A start or a controller restart that ends a release still waiting says so in the log (`ci.release_dropped`) and in the check's status.
    Once the head has its Review 1 the check starts by that, and the release is over without a write.
11. The release is written to the ledger as spent before the check goes to the runner, and the write counts only once the file and its directory are on the disk.
    While that fails nothing starts, and the status names it (`ledger`).
    `check` is sent once for a released key.
    When its answer is lost the controller only asks the runner for the check it has under that key (`joined`).
    That operation starts nothing, and a runner that knows none closes the key, so a late `check` is refused.
    The release is then lost: nothing says whether the check ran, so an admin starts it again.
    A head that leaves and comes back may ask for that closed key once more.
    Nothing began under it, so the check takes the next key: a reviewed head starts its light checks without a new order.
12. The ledger keeps for each ordered check the workgroup it was ordered for.
    When the head is attributed to another workgroup later, only that check waits, and a start of a different check does not release it.

13. **One rule says whether a start past the review rule still stands.**
    It is live only in the memory of the controller process that read it, and there only until something speaks against it.
    In every other case it is revoked: it releases nothing, and the controller ends it `pull_request_left` at the hub at the next chance.
    That end is final whatever the hub's own records say, so the same head that comes back needs its Review 1 or a new start.
    One function revokes (`Controller._revoke`), and four things call it:
    - The pull request is closed or has another head, at every stage before the check began (`_revoke_left`, first in every poll).
      A poll reads the starts before the pull requests, so one list without the head is enough, also when no poll saw that head before.
    - The start is older than what this controller itself saw of the head without a break (`_stands`).
      It may have been given before the controller ran, or a failed read or a full page had hidden it, and the pull request may have left and come back by then.
      The hub says how old the start is (`age_ms`), by its own clocks alone.
      The hub process that took the start noted the moment by a clock nobody sets back (`agent_hub.cistart.age`).
      On Linux that is the time since the host booted (`CLOCK_BOOTTIME`), which goes on while the host is suspended, elsewhere the monotonic clock.
      The age is the larger of what that clock and the wall clock say, so a step of the wall clock back alone makes no start younger.
      A process that did not take the start, as after a restart of the hub, says no age.
      It says none either while its wall clock stands behind the start: that one was surely set back, whatever the other clock says.
      What remains is under "Limits".
      The controller counts that back from the moment it asked, by its monotonic clock, which gives the earliest moment the start can have been given.
      It takes the age as 0.2 % longer (`CLOCK_DRIFT`): each of the two clocks may be slewed by 0.05 % while it is set right, in opposite directions, and the rest is margin.
      The 0.05 % is no fact of every time service but a requirement the [runbook of the hub](../runbooks/hub-operation.md) makes of hub and device; `chronyd` keeps it only with `maxslewrate 500`.
      Only a start given after the last list without the head, or after the controller's own first poll, stands.
      No wall clock of the device counts; an answer that took long and a device that slept make a start older, never younger.
      A start without an age is over.
      What it saw is never written: the ledger of a predecessor that could not write would say too little.
    - The definition of the base changed while the answer to `taken` was missing.
    - The hub refused `taken`: it may keep the row open and list it again later.

    The ledger never says that such a start or a release that waits is live.
    It names both as revoked from the first note on, so no write that fails later can lose a revocation.
    A restarted controller, an older one and a ledger of an older form therefore all find them revoked.
    Only a spent release outlives a restart, because it asks for `joined` alone.
14. `taken` is asked only after the ledger holds the note of the start.
    It stays noted until the hub's last word, or until a read has not listed it two hours after it was noted, by the monotonic clock.
    One the hub lists is never forgotten, nor is any while its list cannot be read, so no clock that jumps brings a revoked one back.
    Nothing is asked or started for it while the page does not show it, except the end of a revoked one.

### What the start causes at GitHub

15. The poll of the CI controller is an open deviation from [E-93](../KONZEPT.md#e-93), not the central synchronization that rule asks for.
    A device reads GitHub there for the platform, and package S10 of [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) ends its reads of facts.
    Until then the poll is no permission: a later change adds no read to it by naming this decision.
    This decision adds no kind of call, and no start of it causes a read of a fact.
    Such starts are those the hub refused before: outside the core repositories, past the review rule, and by the admin role alone.
16. Facts are the open pull requests, the definition, the comments and the Review 1.
    The controller follows no draft for such a start and reads neither the definition nor the Review 1 comment for it.
    On a head its poll follows by itself the start uses what is there.
    That is a pull request ready for review, one with the label `ci`, or one with a clean Review 1 record.
17. While the poll does not follow the head the controller reports `head_not_synced`, the start stays open and reads `waiting`.
    `pr ci-starts` and the pull request's page say what makes the poll follow it; without that the start expires within an hour.
18. The code a check runs on is no fact but content, "the transfer itself" (ADR-2032 section 5), and no package replaces it.
    Row B-059 of the [inventory](../github-request-inventory/runner-background.md) has none.
    [E-102](../KONZEPT.md#e-102) admits the start; once admitted, its check causes exactly the transfer the check of an ordinary start causes on `develop`.
    The poll fetches the code when a check of a followed head is queued and the head has none, and it goes when every check ended.
    The download link is asked for only when the check goes to another device with room and nothing else holds it.
    A check ordered for another workgroup than the one that bears the run looks for no room and asks for no link.
    While no other check of the head waits, its code is not fetched either; the start that releases the check fetches it.
    One that a release alone lets start gets the link after the release was spent, and a link GitHub does not give returns the release.
    The hub's operation causes no call, none is made ahead, and nothing is kept for a start that may come.
    Under the literal words of E-93 this transfer on a device is part of the same open deviation, for every start alike.
19. A comment and a start the hub took before cause what they cause on `develop`.
    S10 ends their reads of facts, the inventory's rows of that package; the transfer stays.

Every call of the controller at GitHub (`src/agent_runner/ci/github.py`) and what causes it:

| Call | On `develop` | A start of this decision |
| --- | --- | --- |
| `open_pulls` | every poll | the same |
| `commands` | every poll while the hub does not offer the action | the same |
| `definition` | a head the poll follows; a draft a command or a start follows | never; it follows no draft |
| `archive` (content) | the poll, once a check of a followed head is queued and it has no code | the same; a draft nobody follows gets none |
| `archive_url` (content) | a check without room here that another device has room for | the same, once the check may start |
| `first_review` in the tick | a head with a held check, once per poll | never; another held check of the head may |
| `first_review` in the gate | a head whose light checks may start, once per poll | the same |
| `first_review_at`, `light_workflows`, `light_started` | the gate of such a head | the same |
| `workflow_inputs`, `head_of`, `dispatch_light` | right before the gate's own dispatch | the same |
| `gate_started`, `gate_due`, `dispatch_gate` | the gate of such a head | the same |
| `ahead`, `open_release` | every poll, per release rule | the same |
| `series`, `listing`, `changes`, `blob`, `released` | every poll, the migration numbers | the same |
| `app_slug`, `token` | by the clock | the same |
| `status`, `check_run`, `tidy_runs` | writes: the result of a check; what stands at GitHub the hub's record says (ADR-4550) | the results of its checks |

After a restart the gate reads the Review 1 of a followed head once more, with or without such a start.
Where such a start left no check held, the gate counts the Review 1 instead of the tick and begins with the next poll, as without the start.
A check the label `ci` queued and only such a start ordered gives a restarted controller no reason to follow a draft without the label.
Where that check had ended in an error whose retry still waited for the hub's schedule, the ledger decides it (`Controller._judge_left`).
Once the schedule is known, or after the five minutes every such decision waits, the check ends with its own error, on its status and on `agent/ci`.
A check that a restart of the runner cut waits for the schedule without that limit, as everywhere.
It is not run again: a run needs the head followed, which is a read, and a new start runs it.
However the results reach GitHub, nothing is read there for that end, nor for the end of such a head that closed or was replaced:

- Where the creation of a check run had no answer, the check run says the end once the hub's record tells what became of that creation, or after the 10 minutes ADR-4550 names, also over a further restart.
  With `reports` at `check_runs` the ledger keeps the decision until then; in the other two settings the commit status says the end at once.
  The check run then follows with the same text, and nothing is posted twice.
- Where `statuses` changed meanwhile, the statuses the earlier setting left `pending` get the end too, the aggregate as well as the one of the check.
  A head that takes the decision over, because the label `ci` came back, goes on with them until the check ended.
- The end is posted on a name only where the ledger proves that no other pull request has anything for that name on the commit (`Controller._sole`).
  The rule is the same for the status of a check and for `agent/ci`, and for commit statuses and check runs.
  For that the ledger keeps, per commit, every pull request that reported there and the names of its checks (`parties`), written before the first report (`Controller._vouched`).
  Where that write fails, the report goes out all the same, except beside a check of such a start (below).
  A check that runs, a head nobody follows yet, a result of any kind and age, a waiting decision and a status still owed all count, under the old and the new `statuses`.
  So does a pull request that closed or got another head meanwhile.
  For `agent/ci` every other pull request that reported on the commit counts, whatever its checks are.
  In every other case, and where the ledger cannot tell, the decision ends without a report on that name, and what stands there stays.
  It then changes nothing of another head either: no other pull request posts its status once more for it (`Controller._alone`).
  Where left decisions share a name and nobody else does, the last one decided posts the end, so there is exactly one.
  The last word "superseded by a newer head" of such a decision, where its pull request got another head and nobody had followed the old one, follows the same rule, asked again with each repeat.
  The ledger names these decisions in `left_ends` while they wait, because their mark in `poll_only` goes with the head.
- That rule is for these ends alone, and for a status `statuses` no longer names (next point).
  Every other last word goes out as before this change, whoever else reported on the commit: the end of a waiting decision an ordinary start or the label `ci` had ordered, for a newer head, a refused head or a changed definition, and that of a head the controller follows or takes back.
  It gives way only to a pull request that is followed and reports the name itself (`Controller._yields`).
- Every report of a pull request waits while the ledger takes no write and another one has a check that only such starts ordered on the commit: a restart would read a ledger that does not name it.
  That holds for the reports of a followed head, for each last word of a head that was replaced, refused or changed its definition, and for every repeat of them.
  A check in a ledger the disk may still hold counts as well, also when the controller itself is done with it.
  A head whose every such check another order named meanwhile has none, although the controller still keeps its entry (`poll_only`): it holds no report.
  Such a last word waits without the limit of one hour the others have.
- A ledger without `parties` proves nothing: every commit it names, and every head of the first list of open pull requests after it, counts as one others may have reported on, for as long as the ledger keeps that commit.
- A pull request whose check runs on after a restart goes on with `agent/ci` as well where `statuses` no longer names it.
  A head posts on a status `statuses` no longer names only while no other pull request has anything for it on the commit (`Controller._may_say`), also as its last word.
  The ledger says which statuses of a head's checks those are (`carried`), so the last word a later start gives that head follows the same rule (`Controller._end_orphan`).
  A left decision that ended there without a report does not count.

`test_a_start_the_hub_refused_before_reads_no_fact_and_fetches_what_an_ordinary_one_does` counts the calls of the same polls.
The facts read are those without the start, and the transfers those of an ordinary start of the same checks.

### Beside the starts of members

20. Such a start may wait for an hour, so it holds up nothing the hub took before this decision.
    A member's start or rerun with write rights is a `duplicate` only of another one given so, and both are served.
    Orders that wait together for one check are fulfilled by one run of it, whoever gave them, and each start keeps its own end and audit.
    An order that comes after that run ended is a new one: it starts a failed check again, as every later start does.
21. The hub orders its own start of the light checks ([ADR-3419](3419-the-hub-starts-the-light-checks-a-controller-owes.md)) beside an open or ended one.
22. On the page the device reads, the members' starts come first.
    The hub's own keep half of the places left, at least one, and take all of them that such starts do not need.
    The statement reads at most 100 rows of each of the three kinds, so many of one kind keep no other one from what it reads.
    The page itself promises no place to each kind: 20 open starts of members fill it, and the others wait until some of them ended.

### What a refusal says

23. A pull request the hub keeps is never answered `404`.

| Answer | Meaning | Next step |
| --- | --- | --- |
| `404 not_found` | no such workgroup, or a pull request nobody keeps | check the reference; it is kept once a session works on it |
| `403` `wg_write` | neither write access nor admin | a member who writes there, or an admin |
| `403` `org_admin` | `past_review` by somebody else | without it after the Review 1, or an admin |
| `403` `wg_archived` | the workgroup is archived, for an admin and for a member who may write there | GitHub's own workflows, or a new pull request |
| `403 mode_needs_instruction` | a session asked | `ci.rerun`; the user or their orchestrator |
| `409` `not_coordinated` | the hub reads the repository for its overview only | the repository's GitHub workflows |
| `409` `no_task` | no task is linked | a session of a task takes it over |
| `409` `other_workgroup` | another workgroup bears the checks | the workgroup the answer names (`wg_id`) |
| `409` `not_open`, `not_the_head` | as before | reopen; the current head |
| `409` `duplicate` | a start of this head waits (point 20), maybe in another linked workgroup | the list of the workgroup the answer names |
| `409` `review1_missing` | no clean Review 1 of this head | review it, or an admin with `--past-review` |

The answer names the other workgroup only to an admin or a member who may read it.
Without a name the command says only that a start waits and when to ask again.
Every member of the organization reads the kept pull requests anyway, so the new answers tell nobody of one they may not know.
A session's `ci.rerun` stays as it was: its task's own pull requests alone concern it.

## The life of a start and of a release

A start past the review rule lives at the controller as a noted start, and from the hub's confirmation on as a release.
Each cell names what happens; the last column names the tests that hold the row, listed below the tables.
"Revoked" is point 13: nothing is released, and the hub gets `pull_request_left`.
Every row but S8, S9, S11, S15, S29, R11 and the missing download link is also an event of the random courses (T).

The start (`StartIntent`):

| Event | Noted, no end asked | `taken` asked, answer missing | Tests |
| --- | --- | --- | --- |
| the answer is lost | nothing was asked | the same end is asked again; nothing starts before the answer | S1 |
| the request never arrives | nothing was asked | the same; the hub takes it when it arrives | S1, S13 |
| the page leaves the start out | stays noted; nothing is asked or started until it is listed again | the same end is asked again | S14 |
| first read after its head left and came back | revoked: by the age the hub says it was given before | not reached | S22, S25 |
| controller restart | revoked, also one the ledger never held | revoked; the check's status names the restart | S2, S22, S23 |
| runner restart | the next poll reads the list again | the same end is asked again; the runner keeps nothing of it | S1 |
| an hour passes | the hub ends it `expired`; the note goes after two hours | the hub took it before, or refuses the end | S3, S15 |
| the device's wall clock is off, or jumps | nothing: no note and no age depends on it | the same | S24, S25 |
| the hub's answer takes long | its age counts from the moment it was asked for | the same | S26 |
| the hub's wall clock is set back | behind the start: revoked on its first read; else nothing, its age counts by the clock nobody sets | the same end is asked again | S27 |
| the hub's host is suspended | nothing: the clock its age counts by goes on | the same | S29 |
| the hub starts again | revoked on its first read; one noted before stands | the same end is asked again | S28 |
| the answer names no age | revoked on its first read | not reached | S22, S28 |
| the ledger takes no write | `taken` is not asked; judged again on the next poll | written before it was asked | S4 |
| a revocation is not written | the ledger names the start as revoked already | the same | S16 |
| pull request closed or another head | revoked, seen before or not; `taken` is never asked | revoked; a `taken` the hub has stays its end | S5, S13, S22 |
| the same head comes back | revoked before; nothing starts | the same | S5, S13, S14, S22 |
| the hub refuses `taken` | not reached | revoked: the hub may keep the row open | S17 |
| the hub refuses `pull_request_left` | `ended` is its last word; after any other refusal it stays revoked while the hub lists it, and two hours | the same | S15 |
| bearing workgroup changed | refused `other_workgroup` | only after a restart, so revoked | S6 |
| definition changed | judged by the new one | revoked, also when the old one comes back | S7, S18 |
| a member's rerun | a start of its own, held for the Review 1 | the same | R9 |
| a second start of an admin | both are noted, taken and ended each | the same | S19 |
| a second controller | the hub ends a start once; the other one drops it | its end is refused; revoked and ended | S8, S17 |
| an older controller's ledger | revoked | revoked | S20 |
| an older runner or controller | reads neither list; the start expires | after a rollback it reads a revoked start | S9, S20 |
| an older hub | lists no such start | not reached | S9 |
| head not followed | waits and is reported; nobody follows it for the start | asked only on a followed head | S10 |
| the code cannot be fetched | not reached | taken; its order waits for the next poll's fetch | S11 |
| a member's start of the head | both are stored and served; a check they wait for together runs once | the same | S12 |

A start outside the core repositories without `past_review` passes nothing over, so it has no revocation.
Its workgroup is compared before `taken` is asked, whoever gave it (S21), and once more before its check starts (R7).

The release (`Exemption`), from the hub's confirmation to the runner's answer, which ends it:

| Event | Ordered or bound to the waiting run | Sent, answer missing | Tests |
| --- | --- | --- | --- |
| the answer is lost | nothing was sent | `joined` finds the check: it is followed, never started again | R1 |
| the `check` never arrives | nothing was sent | `joined` finds none: the release is lost, nothing starts | R3, T |
| the start never left | the release waits again, as unsure as before | not reached: the socket was never open | R2, R14 |
| the page leaves the start out | not touched: the hub ended the start | not touched | T |
| controller restart | revoked; the check waits and its status says why | `joined` alone, under the same key | R1, R3 |
| runner restart | not touched | `joined` finds the check taken up; if none, the release is lost, the check ends `runner_restarted` | R1 |
| the check ended over an hour ago | not reached | the same as a runner restart | R1 |
| the `check` arrives after `joined` | not reached | refused `key_closed` | R4 |
| the closed key is asked for again | goes to the next key and starts there | never sent again | R12 |
| the ledger takes no write | nothing starts and no link is asked for; the status says so | written before it was sent | R5, R13 |
| a revocation is not written | the ledger names the release as ended already | `joined` alone, which starts nothing | S16 |
| GitHub gives no download link | the release waits again, as unsure as before | not reached | R13, R14 |
| another head | dropped | dropped; the run under it ends `superseded` | R6 |
| closed, and opened again | dropped; the check waits for the Review 1 | dropped; a later order gets no release | R6 |
| bearing workgroup changed | only after a restart, so revoked | asked for only while it is the named one | R7 |
| definition changed | dropped | dropped; the new definition's check waits | S7 |
| the platform's retry | not reached | a new key without a release | R8 |
| a member's rerun or start | a new key drops it and says so; else the check runs once | the key stays; the later run waits | R9 |
| a second start of an admin | one release: the next run spends both | `joined` first; the first release starts nothing again | S19, T |
| the Review 1 comes | starts by that, without a write | `joined` first, then by the Review 1 | R10 |
| an older controller's ledger | revoked, as after a restart | `joined` alone | S20 |
| an older controller after a rollback | finds it empty and releases nothing | knows the key as spent | S20 |
| an older runner | not touched | `joined` is unknown: the release is lost, nothing starts | R11 |

The tests are in `tests/platform/runner/ci/`, in `test_starts_controller.py`, `test_start_lifecycle.py` and `test_bypass_rule.py`:

- T: `test_no_course_of_events_runs_a_check_nobody_released` (`test_bypass_random.py`).
  It drives the controller beside the runner's real area and a fake of the hub's endpoints through seeded random courses of these events.
  After every event it checks that nothing ran without a live, unspent release and that GitHub was asked nothing more.
  Whether a start still stands it judges by GitHub's answers alone, never by what the controller noticed.
  At the end no status of a check stays `pending` that no Review 1 and no workgroup holds.
- S1: `test_an_unknown_outcome_keeps_the_intent_and_asks_the_same_end_again`, `test_a_failed_end_keeps_the_intent`
- S2: `test_a_lost_answer_to_taken_releases_nothing_once_the_pull_request_left`,
  `test_an_uncertain_taken_ends_for_good_once_the_pull_request_left`, `test_the_ledger_never_says_that_an_admins_start_is_live`
- S3: `test_a_start_that_expired_while_the_read_failed_is_dropped`, `test_a_refusal_drops_the_intent_and_starts_nothing`
- S4: `test_taken_is_asked_only_once_the_ledger_holds_the_intent`
- S5: `test_a_lost_answer_to_taken_releases_nothing_once_the_pull_request_left`,
  `test_a_start_not_taken_yet_ends_for_good_once_the_pull_request_left`
- S6: `test_an_admins_start_counts_only_for_the_workgroup_that_bears_the_run`
- S7: `test_a_definition_changed_during_a_restart_ends_the_release`
- S8: `test_of_two_controllers_only_the_one_the_hub_confirmed_runs_the_start`
- S9: `test_the_starts_the_hub_refused_before_are_relayed_apart` (`test_starts.py`)
- S10: `test_a_start_the_hub_refused_before_reads_no_fact_and_fetches_what_an_ordinary_one_does`,
  `test_the_poll_that_follows_the_head_takes_the_start_that_waited`
- S11: `test_a_release_waits_while_the_code_cannot_be_fetched`,
  `test_the_code_is_fetched_when_a_check_is_queued_and_dropped_when_all_ended`
- S12: `test_an_ordinary_start_beside_it_follows_the_draft_as_before`,
  `test_a_start_the_hub_refused_before_holds_up_no_member` (`test_admin_and_outside.py`)
- S13: `test_an_uncertain_taken_ends_for_good_once_the_pull_request_left`
- S14: `test_a_start_displaced_from_the_page_stays_known`
- S15: `test_a_revoked_start_the_hub_does_not_find_stays_revoked`, `test_a_note_of_a_revoked_start_is_kept_from_the_restart_on`,
  `test_a_full_memory_never_forgets_a_revocation`
- S16: `test_a_revocation_no_ledger_took_holds_after_a_restart`
- S17: `test_a_taken_the_hub_refuses_without_an_end_is_ended`
- S18: `test_a_definition_that_changed_and_came_back_ends_an_uncertain_start`
- S19: `test_the_admin_s_starts_that_wait_for_one_check_are_one_release`
- S20: `test_what_an_older_controller_wrote_as_live_is_revoked`, `test_the_ledger_never_says_that_an_admins_start_is_live`
- S21: `test_an_admins_start_outside_the_core_repositories_counts_only_for_the_workgroup_that_bears_the_run`,
  `test_an_admins_start_in_a_core_repository_needs_no_comparison_of_the_workgroup`
- S22: `test_a_head_that_left_before_its_first_sighting_ends_the_start`,
  `test_a_start_of_a_head_the_younger_list_does_not_show_is_over`,
  `test_a_start_the_controller_cannot_place_after_its_first_poll_is_over`,
  `test_what_a_controller_saw_leave_and_could_not_write_is_over_for_the_next_one`
- S23: `test_a_crash_after_the_hub_took_the_start_says_so`
- S24: `test_a_clock_that_jumps_never_brings_a_revoked_start_back`
- S25: `test_no_clock_of_the_device_says_how_old_a_start_is`
- S26: `test_an_answer_that_took_long_makes_no_start_younger`
- S27: `test_a_hub_clock_set_back_makes_no_start_younger`, and at the hub
  `test_the_age_of_a_start_does_not_go_back_with_the_hubs_clock` (`test_admin_and_outside.py`)
- S28: `test_a_start_a_hub_that_began_again_no_longer_places_is_over`
- S29: `test_a_hub_that_slept_and_was_set_back_makes_no_start_younger`, and
  `test_the_noted_clock_goes_on_while_the_host_is_suspended` (`test_view.py`)
- The retry decision of a draft nobody follows: `test_a_retry_decision_of_a_draft_not_followed_ends_its_check`,
  `test_a_retry_decision_github_did_not_hear_of_outlives_a_restart`, and with every request to GitHub counted
  `test_a_left_decision_reads_nothing_at_github` and the tests after it (`test_left_reports.py`);
  beside another pull request at the commit
  `test_a_left_decision_ends_a_name_only_where_nobody_else_has_anything_for_it`,
  `test_a_left_decision_asks_no_other_head_to_report_once_more`,
  `test_a_last_word_beside_a_left_decision_waits_until_the_ledger_names_it`,
  and for an ordinary decision there
  `test_an_ordinary_waiting_decision_ends_as_before_beside_another_pull_request`
- R1: `test_a_spent_release_starts_one_check_whatever_the_runner_forgot`, against the runner's real area
- R2: `test_a_start_that_never_left_keeps_its_release`
- R3: `test_a_restart_ends_the_release_that_waits_and_follows_the_check_that_runs`,
  `test_a_crash_at_the_start_of_a_released_check_never_gives_its_release_to_a_rerun`
- R4: `test_a_check_that_arrives_after_the_runner_said_there_is_none_starts_nothing`
- R5: `test_a_release_the_ledger_does_not_take_starts_nothing`
- R6: `test_a_spent_release_ends_with_the_pull_request`, `test_a_pull_request_closed_during_a_restart_takes_the_release_along`,
  `test_an_admins_start_past_the_review_rule_runs_the_checks_of_a_head_without_a_review_1`
- R7: `test_an_admins_start_counts_only_for_the_workgroup_that_bears_the_run`,
  `test_a_taken_start_never_goes_to_another_workgroup_after_a_restart`, `test_a_check_of_another_workgroup_asks_github_for_nothing`
- R8: `test_the_hub_s_retry_of_a_released_run_waits_for_the_review_1`
- R9: `test_a_released_start_without_an_answer_is_only_asked_for_under_its_key`,
  `test_a_release_that_ends_while_it_waits_is_said`
- R10: `test_a_head_reviewed_meanwhile_needs_no_release`
- R11: `test_a_runner_that_cannot_say_starts_nothing`
- R12: `test_a_release_spent_on_a_closed_key_goes_to_the_next_one`,
  `test_a_head_that_came_back_after_a_lost_release_starts_its_light_check`
- R13: `test_a_release_asks_for_the_link_only_once_it_is_spent`
- R14: `test_a_release_given_back_keeps_what_was_unsure_before`

## Mixed versions and rollback

The migration `20261230054312_ci_start_past_review` only adds four columns and widens a check.
The hub before this decision names its columns, so it reads and writes as before:

| Statement of the previous hub | An outside start | An admin's start past the review rule |
| --- | --- | --- |
| `PULL`, a new start | none: `404 not_found` as before | an ordinary start needs the Review 1 |
| `OPEN_HEAD`, the duplicate | never asked for one | an open one makes a second start a duplicate |
| `OPEN_OF_WGS`, the device's read | not listed | in `starts`; the controller holds it for the Review 1 |
| `END`, `ONE`, the device's end | matches none: `409 not_open` | ends it as an ordinary one |
| `OF_PULL`, the page | reads `not_open` | shown without the mark |
| `OUTDATED`, `LOCKED`, the job | ended `not_open` | ended as an ordinary one |
| `INSERT` | writes none | `past_review` and `by_admin` false by their default |

The previous hub shows a start by the admin role alone among the ordinary ones, and a controller takes it like one.

An older runner or controller ignores the two new lists, so such a start expires after an hour and never runs unchecked.
An older runner does not know `joined`: a spent release whose answer was lost is then lost, and nothing starts.
The previous controller on this controller's ledger finds every start past the review rule with the end `pull_request_left`.
It finds every waiting release empty, so it releases nothing and ends the starts at the hub.
Every unreviewed check then waits for its Review 1, and an order still pending is followed as an ordinary one.
This controller reads what the previous one wrote as live in the same way: revoked.
A controller from before `outside` compares no workgroup of a start marked `by_admin`, so this hub marks no start outside that way.
A hub from before `outside` does not say it, so this controller compares the workgroup of every such start.
The ledger of a controller from before `outside` may hold such a start without its workgroup.
The hub's list places it anew: it takes the workgroup the list names and is judged for it, also where `taken` was asked already.
Only one the hub says is of a core repository goes on without a workgroup, and the ledger says so from then on (`core`).
One whose `taken` the hub confirmed and no longer lists starts nothing, because the answer names no workgroup; a new start runs the check.
That also ends an admin's start of a core repository that waited for this answer across the upgrade.
An order such a start had already given waits in the older ledger without a workgroup as well.
This controller marks what it writes of such orders (`scoped`) and drops an order of an entry without the mark unless `bearers` names its workgroup (`ci.order_unproven`).
A check the older controller had queued for such an order already comes back with its head; `bearers` then names nobody for it (`NOBODY`), so it waits like a check ordered for another workgroup until a new start orders it, and a check that runs is left alone.
The marker stands before the entries `bearers` kept, since that order is older than they are, so a later order of every light check without a workgroup still lifts it; where the older controller wrote the check as an order without a workgroup beside another check's workgroup, the marker takes that place.
That holds for an order of the check as the ledger names it, not for one to run it again: an ordinary start of the check leaves the mark of the order to run it again in the ledger, so an order without a workgroup beside that mark alone may be the later start that lifts, and it stays.
That is a limit this decision accepts: where that order without a workgroup was the older controller's own, a run it had queued for the order to run the check again still starts for the workgroup that bears the head, as before this marker; the ledger does not tell the two apart, and holding both would hold a check a person started.
Where `bearers` does not hold the check at all, the marker is set for an order to run it again as for every other.
A check the older controller had already queued for such an order is not cancelled: the ledger does not say which queued run came from it.
An admin's start in a listed repository may then be refused `other_workgroup` until the hub is deployed.
A hub from before `age_ms` does not say the age of a start, and a runner from before it does not relay it.
This controller then ends every start past the review rule `pull_request_left`.
So the hub is deployed first, and the runner with this controller or before it.
A hub of #4562 counts the age by its wall clock alone, so with it a step of that clock back still makes a start younger, whatever controller asks.
The field itself is the same for every hub, runner and controller that knows it.
A controller of #4562 leaves the retry decision of a draft it does not follow open; the next one decides it from the same ledger.
That ledger does not say who else reported on the commit, so such a decision ends without a report.
The previous controller goes on judging by `created_at` and the clock of its device, whatever hub and runner it has.
`pull_request_left` stands for a revocation after a restart as well: a reason of its own needs a migration, and an older hub refuses it.
An older hub refuses the field `past_review` and the new reasons with `400 request_invalid`.
The controller then ends the start with the reason that hub knows.

The first form of this decision (#4463) also knew the reason `archive_not_synced`; its follow-up (#4470) took it back.
Its migration stays as it is, so the check of `ci_start.waiting` still allows the value, and no code writes it any more.
A controller of the first form gets `400 request_invalid` for it, says so in its log and leaves the start open, as it would without the report.
A row that holds the value reads `waiting` null, and the audit contract keeps the reason for the rows written with it.

No statement of this decision at the hub reads GitHub or makes a row due for a read of it ([E-93](../KONZEPT.md#e-93)).
It writes `hub.ci_start` and `hub.audit` alone, and no job that reads GitHub picks its rows by either.

## Limits

- A draft the poll does not follow gets no check of such a start, while GitHub starts a workflow there on a dispatch.
  [E-102](../KONZEPT.md#e-102) asks for the start and E-93 forbids the read, so the start waits and names what brings the head.
- A pull request that closes and opens again between two polls was never seen closed.
  What then runs is what the admin ordered at that same head, once.
- A controller restart ends every start past the review rule that waits, and every one given before its first poll.
  So a start given while the device was away does not wait for it: the hub shows `pull_request_left`, and the admin gives it again.
  The status of a check says so and names the command (`pr ci-start --past-review`), also where the hub had the start as `taken`.
- GitHub's list may be behind the hub for a moment after a push or a reopening, and a start given in that moment is revoked.
  The admin gives it again: a list that says "not there" is never taken for a late one, because that is what let a closed one through.
- A check such a start began is followed to its end, also when the controller restarts and the draft lost its label meanwhile.
  The poll reads the definition for that head until the check ended, as it does without the restart.
- A start given before a restart of the hub that no poll had read yet is over, because the new process does not know its age.
  The admin gives it again.
  That counts on the one hub process a database has ([hub-operation.md](../runbooks/hub-operation.md)); with a second one a start the other took is over as well.
- A step of the hub's wall clock ahead makes the open starts older, so one of the minutes before may be over although its head stayed.
- A step back behind a start ends that start if no poll had read it yet; the admin gives it again.
- Two cases can still make a start too young, so that one given before a closure is taken for a later one.
  - Every clock of the hub's host stands still for a while, as when a hypervisor stops the whole guest, and the wall clock is then behind the true time by more than it stood still or was never put right.
    Then no clock of the hub knows the true age.
    The same holds without a hypervisor on a system without `CLOCK_BOOTTIME` whose host was suspended.
    A wall clock behind the start is noticed; one set back by less than the start's true age is not.
  - The clocks of the hub and of the device run apart by more than the 0.2 % of `CLOCK_DRIFT`.
- Where the hub's record cannot tell for 10 minutes what became of a check run asked for, the end goes to the check run before it.
  One GitHub made all the same stays `queued` until the record names it, and is ended then (ADR-4550, amendment, point 1).
- A status or check run that pull requests share at one commit may stay `pending` after a left retry decision, as before this rule: the decision ended without a report, and nobody else reports there any more.
  That is so where the other one closed or got another head, where its result came before the pending status of the decision, and at every head that was open when a controller read a ledger from before `parties`.
  It is so for `agent/ci` as well where two left decisions share a commit and one of the pull requests also has a check there that ended otherwise.
  The waiting decision of an ordinary check is not concerned: its end goes out as before this rule.
  The same holds for a status `statuses` no longer names on which another pull request has a result: a check that runs on says nothing there.
  A new start, the label `ci` or a new head ends it.
  A check run is ended with the text of a head no longer checked once the pull request of the decision leaves the commit.
- The controller keeps what only such starts ordered for at most `ORDERS_SEEN_MAX` heads (`poll_only`), the oldest out first.
  A left decision whose mark went is no longer known as one: a restarted controller follows its draft for it, as for an ordinary check.
- A ledger file that is lost altogether cannot be told from the first start of a controller, so nothing marks the commits of before.
  Neither is a pull request marked that closed before the upgrade, or was missing in the first list after it, and comes back to its commit later.
- While the ledger takes no write, a pull request reports as before where no check of such a start is on its commit.
  If the controller stops before a write succeeds, no ledger names that report.
  A left decision that another pull request gets on the same commit after that can go over it.
  Holding every report until the disk takes a write again would stop the checks of ordinary pull requests.
- Last words that wait for the ledger are in memory only, as those GitHub refused: a restart loses them, and 200 wait at most.
- The hub may refuse `taken` because its records do not show the head just then; the start is revoked, and the admin gives it again.
- A released check whose answer was lost runs to its end unobserved when the pull request closes meanwhile, as on `develop`.
- A head pushed past the platform is `not_the_head` until the hub's next read, also for an admin; the step is to ask again some minutes later.
  Outside the core repositories that read may take half an hour for a quiet pull request, and it never comes where the GitHub App cannot read the repository.
  There a session of the pull request's task or of an admin's task reads the pull request and records its Review 1 of that head; the refusal names that step.
  The record makes it the head the hub keeps only under the conditions of ADR-4405: the session's read began at least five minutes after the newest registration of a push and after every read and registration the row keeps, and the hub still takes a record of that review.
  A read of the hub that saw the earlier head again meanwhile keeps the row; the session then reads the pull request once more and gives the same record again.
  Without such a record an admin's start past the review rule has no way at that head.
- An `unserved` start is only known after a controller's poll; with no controller in the workgroup at all the start expires after an hour.
- While the review comments decide (`records_decide` off), the hub knows no Review 1 outside the core repositories: a member's start there is `review1_missing`.
- A release pull request no task leads is `no_task` for an ordinary start; its ended checks run again with `--rerun`.
- An archived workgroup has no way back, so its pull requests get no checks of the platform.

## Alternatives

- Keep the keys of every started check on the runner's disk: a second durable record beside the ledger, with its own expiry.
  The ledger already says that the key is spent, so asking without starting needs no other one.
- Follow the draft for the retry decision that waits after a restart: that reads its definition, a fact, for a start of this decision alone.
- Let such a start follow the draft, as an ordinary one does: that reads its definition, a fact, which E-93 excludes.
- Let the poll fetch the code of every followed head ahead and keep it, at most 8 GiB, so that a start finds it: it was built first and removed.
  It moved the code of heads nobody starts a check of, kept files on a device that [E-96](../KONZEPT.md#e-96) wants as it was, and filled a small disk.
  A start whose code was dropped for room waited for a fetch that never came.
- Count the code as a triggered read and let the start wait for it: then nothing fetches it for a head without a light check.
  An admitted start would be held where an ordinary one runs, which E-102 forbids.
- Drop the noted starts of a closed pull request at the controller alone: the hub lists them again when it is back.
- Leave a start alone whose head no poll has seen, because the list may be older than the start, as the first form of #4503 did.
  A pull request that closed before the next poll and opened again then ran its check without the Review 1.
- Tolerate one more poll for a head the controller never followed: the pull request may be back by that poll, which is the same hole.
- Keep in the ledger since when each head stands, so that a start given while the controller was away still counts: it was built first and removed.
  Where the last writes failed, the next controller did not know of a closure its predecessor had seen, and the check ran without the Review 1.
- Compare the hub's time of the start with the clock of the device, as #4503 did.
  With a clock up to two minutes behind the hub's, which the hub accepts, a start given before a closure looked younger than it, and its check ran.
- Add those two minutes to the comparison as a margin: every start given within two minutes after a push or a reopening would be refused.
  An admin gives one exactly then, and a clock that jumps further would still let one through.
- Count the age by the hub's wall clock alone, as #4562 did: that clock set back by some seconds let a start given before a closure run.
- Count the noted moment by the monotonic clock everywhere: on Linux it stands still while the host is suspended, and a wall clock set right afterwards then hid that time.
- Trust the noted clock also while the wall clock is behind the start: where the noted one had stood still, the age was too low.
- Keep the hub's boot and its boot clock in the row of the start: a migration that gains only the starts of the last poll before a restart of the hub.
  A hub on another host, or one that booted, has no use for them.
- Take the time of the database: that is a wall clock as well, and PostgreSQL offers no other one.
- Number the starts and the hub's answers instead of timing them: exact only when the controller asks the hub once more after each list of pull requests.
  Without that second call it refuses starts given right after a push or a reopening, or leaves a gap.
- Let the hub revoke by its own rows of the pull request: they may lag, and the controller sees closures they never show.
- Let the controller watch the hub's clock from poll to poll and correct the age: a step back and one ahead between two polls cannot be seen.
- Tell a start's place by the order of the hub's lists: one the list before the closure did not name came after it.
  The hub leaves a start out while its own records show another head, and when the page is full, so a missing name proves nothing.
- Mark a revocation in the ledger when it happens, as #4470 did: the mark is lost when that one write fails.
  The record that then stands on the disk says that the start is live.
- Hand waiting releases over at a clean stop of the controller: the mark has to be taken back by a write as well.
  Where that write fails, a later restart finds a release that is over.
- Store a start of a head the hub does not keep and let it wait: it was built first and removed.
  An admin's bypass at such a head became an ordinary start, and every reader had to know a start that may not start yet.
- Keep the creating workgroup in a column of the row: a second truth beside the links, which name it already.
- End a start `repository_not_served` with the first controller's report: with two controllers in a workgroup it would end a start the other one serves.
- Let the hub keep which repositories each controller serves: a new report of every device for one sentence, while the next poll says it.
- One workgroup per pull request in the ledger: a start of one check by a second workgroup then released what the first one had ordered.
