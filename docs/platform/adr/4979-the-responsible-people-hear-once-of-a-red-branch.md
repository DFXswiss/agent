# ADR-4979: The responsible people hear once of a red branch and once of a green one

Status: Accepted (2027-01-01), under rule [E-105](../KONZEPT.md#e-105): an event brings the news, and a timer is only the net behind it.
It builds on the red phases of [ADR-4679](4679-the-hub-names-a-red-branch-with-its-cause.md) and amends its point 11.

- [KONZEPT](../KONZEPT.md): [E-105](../KONZEPT.md#e-105), [E-58](../KONZEPT.md#e-58), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: When a listed branch turns red, the admins of the organization and the people responsible for the pull requests in question get one notice, and one more when it is green again.
  A key in the database keeps each of the two to one per red phase.

(Numbered after its pull request, `adr/README.md`.)

## Context

Since ADR-4679 the hub knows since when a branch is red and why, and a page shows it.
Nobody is told: a person learns of a red `develop` only by opening that page.
A notice per commit would be no help either, because a red branch gets many commits before it is green.

## Decision

1. **Two notices per red phase**, `branch.red` and `branch.green`, for every listed branch of a listed core repository: `develop`, `staging` and `main` alike.
   They name the branch, the repository and the kinds of cause, and open `/o/:org/repos/:owner/:name/branches`.
2. **Once, by a key.**
   `hub.core_branch_notice` has the key (red phase, side), and its row is written in the transaction that opens or ends the phase.
   The rows of the people in `hub.notification` and the audit row come in the same transaction.
   So neither a restart nor a second job tells it again.
3. **Nothing in between.**
   A new commit, another cause and a changed cause send nothing; the page shows them.
   The green notice names every kind of cause the phase had.
   A branch that turns red again is a new phase with two notices of its own.
4. **A phase that is over before its first notice was sent sends both**, the red one first.
   The rows of both are written by then, and a person who finds only the green one in the list would not know what it ends.
   A notice of a branch goes out only once every earlier one of that branch is sent or has failed, so the last one a person gets says how the branch stands.
   Earlier is the one written earlier (`place`), not the one whose phase has the smaller ID: two IDs of one millisecond have no order.
5. **A cancelled run alone is told to nobody.**
   Such a phase is `held`; when another cause joins, it is told then, once.
   If none does, its end is told to nobody either.
6. **The end goes only to those who heard of the begin.**
   A branch the hub no longer follows is not green, so that end is told to nobody.
   A phase that was red before this release has no row and sends nothing at all.
7. **Who is responsible** follows from what the hub already stores:
   every admin of the organization, and the responsible person of each pull request the causes name when the notice is written.
   That person is the one of `hub.core_pull.responsible_task`: its assignee, else its owner, an agent standing for its user.
   Only active user members of the organization are told, who are the people that may open the page.
   No code names anybody, and the admins are changed in the organization and not by a release.
8. **A person's own setting** is the preference `branches` of `work_notifications`, one for both notices.
   The stored choice holds whether the feature `work_management` is on or not.
   The switch itself is shown, answered and taken only while that feature is on, as for every key of that object, so an answer with the feature off stays as it was.
9. **Sending** is a transaction of its own behind the one that wrote the rows, by the pass of `pulls.red_branches` that judged the branch.
   Its commit sends the rows as the frame `notification`, which every other kind has too; neither kind is pushed to an installed app.
   The sweep every minute sends what is left and logs a notice nobody had tried as a defect.
   A pass knows the notices it wrote itself and sends them at once; any other one that nobody tried it leaves for ten seconds (`OWN`, beside `QUEUED` of ADR-4679), because the hub that wrote it does the same.
   A notice that waited for an earlier one of its branch is sent by the hub that ended the earlier one, so its ten seconds count from then (`free_at`), and it is no defect before they are over.
   A job takes one notice at a time with `SKIP LOCKED`, commits its try with the time of that moment, and leaves a failed one alone for 30 s.
   That moment is the one in which it has its connection, so the wait for one is no part of the 30 s.
   It then keeps the row locked from the look whether the try is still its own until the end is written, and reads the unread counts on that same connection.
   So a hub that was held up neither sends a notice another one took over nor overwrites its end, and a failure at one branch costs no other branch a try.
   The frames go out with the commit that writes `sent`, so a hub that stops has done both or neither.
   Each frame says when its count was read, so a hub that delivers it does not count again and no later message waits for that.
   One round tries a notice once, however long the try took; one that failed waits for a later round.
   Who sends a notice has the turn of its branch until the end is committed, by a lock of the transaction, and sends at once the one that waited for it and no other.
   Who writes a notice needs no turn (#5785), so the change of the phase and its notice are stored in any case, also when the branch turns again a moment later.
   An end that began before that commit may not see the new notice, so the round behind the commit first asks whether the turn of the branch is free.
   If it is, every such end is committed and the round finds the earlier notice ended, and every later end finds the new one.
   If it is not, the hub keeps the notice as its own and comes again soon.
   Nobody waits for the turn, because a hub may hold it for as long as it waits for the lock of the audit chain: the database answers at once whether it is free.
   A hub that sends a notice asks before it sends anything, and gives its try back when the turn is taken.
   In both cases it comes again after 0.25, 0.5, 1, 2 and then every 4 s.
   That uses up none of the five tries, and a later notice of the branch still waits for the earlier one, so red stays before green.
   Giving back sets `free_at` anew, so another hub leaves the notice to this one for ten seconds more.
   After five tries the notice is `failed`, with a second audit row and an error in the log; the row stays in each person's list.
10. **Audit:** `branch.notice` with the side, the reason (`turned_red`, `cause_joined`, `checks_green`, `undelivered`), the kinds of cause and the number of people, also when that is zero.
11. **Names from GitHub are plain data of a bounded form**: an owner and a name as GitHub allows them, and a branch of at most 255 printable ASCII characters.
    With any other name the notice has the plain sentence without it, its `ref` is answered as null, and it opens the organization's home.

## Consequences

- The branches of the other covered repositories ([ADR-4518](4518-the-pull-requests-page-covers-every-repository-of-every-webhook-owner.md)) send nothing, because the hub stores none of them (ADR-4679, point 2).
- A pull request whose merge reaches the hub after the branch turned red is not named in time, so its person is not told; the admins are.
  The same holds for the pull requests of a cause that joins later.
- Without work management a person cannot change the preference; a choice stored before still holds.
- A try counts as sent with the commit that sends its frames; a browser that is closed reads the row from the list.
- The list holds a notice once, and a browser gets its frame once: the frame and the note that it was sent are one commit.
- The one frame and the order of the frames hold among hubs that run this version (#5696).
  While a deploy replaces a hub of the version before, that one still sends its frames beside its commit and takes no lock of the branch.
  In that time a frame may come twice when that hub stops in between, or behind the frame of a later notice, and a notice that waited may go out only with a sweep, which logs it as left behind.
  The list stays right all the same, because the key and the order of the rows are the same in both versions.
- A hub of #5696 uses the same lock as one of #5785 and only waits for it, so the two keep the turns also while a deploy replaces one by the other.
  Until the older one is gone, it may still stand still while another hub has the turn.
- A notice whose hub stopped before sending it comes with the next sweep of a running hub.
  Two sweeps lie one to two minutes apart, because a pass an event woke begins the wait anew: so it comes about 130 s after it was written at the latest, or about 150 s when its try was counted already.
  Where no other hub runs, it comes with the first pass after the restart, which an event brings at once and the sweep within its first minute and a short offset.
- A notice that cannot be sent holds back the later ones of its branch until it has failed: five tries, in sweeps one to two minutes apart, so about four to eight minutes.
  Passes that events wake come between them and may try it again after 30 s, so about two minutes at the least.
- Load, calculated from the code: one statement more per sweep, so one per minute, and two more after each notice that was tried to its end.
  A red phase costs about seven statements and one insert per person when it opens, and about six, one count and one message on the live bus per person to send; its end costs the same.
  A round with notices of its own asks for their turns in one statement more.
  A turn another hub holds costs one short pass per try, with that question and at most two small writes per branch, so at most one pass every 4 s once the first four are over, and only while it is held.
  No model takes part.

## Alternatives

- **Waiting for the turn with a time limit**: refused, each pass would still stand still that long, and every other branch with it.
- **The turn for the writer as well, which rolls the change of the phase back without it**: refused, a branch that turns again before the next try would lose the phase and its notices for good.
- **A list of recipients per repository**: refused, the role of an admin and the responsible task already say who it is, and a second list would have to be kept beside them.
- **Telling every member**: refused, most of them can do nothing about it.
- **`agent_hub.notifications.work.notify`**: refused, it writes only for a task and only while work management is on.
- **Looking for an earlier notice before sending**: refused, two jobs at once would both find none.
- **Neither notice for a phase that was over early**: refused, a branch that was red for a minute may have let a broken release through, and the audit would say that somebody was told.
- **A push to the installed app**: left out, a red branch wakes nobody at night.
