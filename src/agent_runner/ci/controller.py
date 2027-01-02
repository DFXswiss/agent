"""The CI controller `agent-ci` (decision D-3 (b), spec 16 section 18.1): a service of its own, under its own account,
next to `agent-runner` on a pool device. No GitHub Actions, no GitHub runner, no webhook (decision of 2026-11-30):
the controller asks GitHub itself and runs every check through `agent-runner`.

Every `poll_seconds` (`poll`), per repository of the configuration:

1. **Open pull requests** (`AppGitHub.open_pulls`). A head the controller follows whose pull request is no longer open
   ends: its checks are cancelled (`closed`). A pull request whose head moved on ends the old head's checks at once,
   in the same poll, also the running ones (`superseded`; their statuses become `error` "superseded by a newer
   head"): a new commit cancels the CI of the older commit (ADR-889 rule 5).
1b. **The gate of GitHub Actions** (`_gate`, ADR-1145): a pull request whose light checks may start (no draft, or a
   draft that carries the label `ci`) and whose current head has the defect-free Review 1 comment the A38 guard counts
   (`AppGitHub.first_review`) gets the gate `.github/workflows/ci-after-review-1.yml` started once per pull request
   and head (`AppGitHub.dispatch_gate`, kept in the ledger as `gated`) - also when a person set the label on GitHub
   after the comment, which no workflow trigger sees, and for a comment whose spaced JSON the gate's job condition
   skipped. It is not started when each light workflow has a run on the head already (`AppGitHub.gate_started`: the
   gate dispatched them), and only when the comment's own gate cannot have started them (`AppGitHub.gate_due`: the
   label `ci` came after the Review 1 comment and no dispatched run of the gate since it, named `gate pr <n>
   dispatch`, is still queued or running, or the gate's own run of that comment, named `gate pr <n> comment <id>`, has
   ended without dispatching every light workflow; while that run is not listed within `GATE_RUN_CREATED_S` (600 s) of
   the comment, or still runs, nothing is started, and a run not listed once that window has passed never comes, so the
   gate is dispatched once for the head; only a block of the first review run counts as the Review 1 comment),
   so never in the window between the comment and the dispatch of its gate - also not for the platform's own Review 1,
   whose label comes right before the comment, nor while the platform's own start of the gate after it added the
   label (`pull_update.start_gate`) has not dispatched yet. A repository without the gate answers `404` (`absent`);
   every outcome is logged (`ci.gate`).
1c. **The light checks without the gate** (`_light`, `agent_runner.ci.light`; ADR-902 addendum of 2026-12-18): a
   repository whose trusted default branch's `.github/pr-guard.json` names `lifecycle.light_workflows`
   (`AppGitHub.light_workflows`, read at most once per `poll_seconds`) has no gate any more; for it the controller does
   what the gate did, under the same start rule as step 1b (no draft, or a draft with the label `ci`; the defect-free
   Review 1 comment of the current head that the A38 guard counts; once per pull request and head, `gated`): for a pull
   request of the repository itself (no fork) into `develop` whose head branch is not `develop`, `staging` or `main`,
   it reads each listed workflow at the head commit (`AppGitHub.workflow_inputs`) and dispatches it on the head branch
   (`AppGitHub.dispatch_light`) only when its `workflow_dispatch` declares the input `head`, passing exactly the inputs
   it declares among `pr`, `head` and `base`; a workflow that already has a run on the head created since its Review 1
   comment (`AppGitHub.light_started`, `AppGitHub.first_review_at`) is not dispatched again, and an older run there (an
   earlier head's dispatch that landed on this commit and failed its head check) does not count. Right before each
   dispatch the pull request's head is read again (`AppGitHub.head_of`): a moved head starts nothing more and marks
   nothing. A head moved after the dispatch is refused by the workflow's own first step. A failed read
   or dispatch at GitHub is logged (`ci.github_failed call=gate`) and asked again on a later poll; a file the guard's
   schema refuses starts nothing. A repository without the key keeps step 1b unchanged.
2. **A new head** is attributed (`attribution.attribute`, the runner's records of this device, else the hub's link of
   a pull request another device's session created; spec 16 section 18.6): a pull request that no session of the
   platform created is refused - audited when it is refused (`ci.job` `refused` under the repository's fixed task,
   result `denied`; the controller remembers the refused head in memory and does not audit it again while it
   does), counted, and nothing runs, no status is written. First, though, a
   release rule of the repository (`releases`, `attribution.release_attribution`; extension of D-12 of 2026-12-06):
   a pull request from the repository's own branch (equal repository IDs, no fork) with exactly a rule's head and
   base branch is served whoever opened it, attributed to the fixed task (audited `accepted` with basis
   `repository_task` and reason `release_rule`; the log line `ci.head_accepted` ends with `rule=release_rule`), and
   is never held for Review 1.

   **The CI start rule** (ADR-889) comes before this step: a pull request that is a draft without the label `ci`
   (`light_allowed`; the label compared without case) is not even attributed - no audit, no status, no archive, no VM -
   unless a person's manual command names its head (step 2a) or the ledger names checks of exactly that head that were
   open at a restart (`_orphaned`, "The ledger" below) - or, while the review records decide, the hub names a clean
   Review 1 record of exactly that head (`_recorded`; not for a release rule's pull request): there the record starts
   the light checks and the label is no condition, so such a head counts below like one under the label.
   Once accepted, a head gets runs only for what it may start (`_grow`): its **light** checks
   (`definition.Check.kind`) while its pull request is not a draft or carries the label `ci`, also a release
   rule's head - queued, they start only once the head's Review 1 comment exists ("held" below, ADR-902);
   a **heavy** check never, whatever asks for it (ADR-4552, the owner's rule of 2026-12-30: heavy checks are forbidden
   in the CI) - no pull request event, no label, no release rule, no command, no start of the hub, no rerun, no retry
   and no restart. The head is followed with the light checks of the definition alone (`_accept`, `Head.checks`), so
   nothing below knows a heavy one; what an earlier controller had started of them is cancelled and what it had queued
   ends `NO_HEAVY` (`_end_heavy`). The heavy suites run outside the CI, and a light check judges the rows that record
   them. A head whose checks are all heavy stays followed without a run and without a status. A light check
   that is still queued when its pull request becomes a draft without the label again waits ("waiting for the label
   ci or ready for review"); one that runs then is stopped in the runner,
   so it keeps no VM, and waits the same way (`_pause`). The label `ci` set or the draft marked ready later queues the
   light checks of the current head on the next poll (they start once its Review 1 comment exists), once per head: a
   head that ran them under the label keeps those runs when it leaves draft, so the lifecycle guard's own Ready starts
   nothing again. A heavy check posts no status and the aggregate does not wait for it.
2a. **Manual start** (`_orders`, ADR-889): the newest comments of the repository (`AppGitHub.orders`) are read once
   per poll; a comment `/agent-ci run <head sha> [<check> ...]` of a person's account with write access starts, for
   exactly that head of an open pull request, the named light checks; without names it starts nothing
   (`ci.order_dropped reason=no_heavy_checks`), and a heavy check it names stays unstarted (step 2); a command for
   another head (an older one, or one of another pull request) starts nothing (`ci.order_dropped reason=not_the_head`,
   logged once) but is read again on every poll, so a command for a head newer than the poll's list of pull requests
   applies once that head is listed; a check that already has a run on the head is not started twice - except one
   whose status is `error` (a fault of the platform, or a run that ended `cancelled` while its head is followed, such
   as by used-up credit): a new command that names it replaces that run by
   a new one (`_order_again`, the restart path of a person, or of a session on a person's order); that is never a
   check that ended `success` or `failure`. A check
   a command names runs also on a draft without the label `ci` (`Run.ordered`), also one that already waits there,
   queued or stopped by `_pause`. **A replay never starts a check again; only a new comment
   does**: every handled command is kept in the ledger with its head and names (`handled`) as long as the read of the
   newest comments returns it - also while its pull request is closed or its head is pushed over, since a reopen or a
   push back makes that head current again - and so is a command not applied yet (`pending`); a restarted controller
   skips every comment the ledger names. An ordered check that was
   queued or running at the restart comes back from the ledger's head (`_resume`), also on a draft without the label
   `ci` (step 2); one that had ended stays ended. A check started so waits for the head's Review 1 comment like every
   other (ADR-655, below); the head of a release rule's pull request does not.
2b. **Start as a platform action** (`_starts`, docs/platform/pull-request-records.md "The comments end"; the hub's
   switch `ci_start_action`): a member with write rights asks the hub to start checks of a head
   (`agent_hub.cistart`); the hub checks the rights, the head, the open pull request and the head's Review 1 itself.
   Once per poll the runner reads the hub's open starts of the device's workgroups whose head is still the head of the
   open pull request (`starts`); each becomes an intent kept in the ledger (`start_intents`), and its head is followed
   as for a pending command. With the definition the controller follows that head with, the names are judged by the
   comment command's own rule (`orders_check`: a named light check): the intent is
   ended `taken` at the hub (`start_end`), or `refused` `unknown_check` when a name is no light check of it or a
   member's start names none (`ci.start_ended number=<n> reason=unknown_check`). A start the hub ordered itself for
   light checks this controller owes (ADR-3419, the runner's list `automatic`) names none and orders every light check
   of that definition (`ALL_LIGHT`). While the read of the starts fails, no intent's end is asked for the first time:
   only the next read says whether the hub still lists the start and whether the hub ordered it itself. The hub's
   answer to an end says the latter again (`automatic`), for a start an older controller saved with names. A name no
   check holds refuses a start only once it is known to be a member's: the hub's own, listed with names by an older hub,
   may name a check the base renamed since. Only a `taken` the hub confirmed becomes a pending command exactly as a
   comment's, from where it starts like a comment (`_take_orders`, `_grow`); an unknown outcome keeps the intent and
   asks the same end again, also after a restart, and the hub answers the repeat of its own end with the same
   state. The hub's end is conditional, so a start applies at most once, also across restarts and
   between two controllers. The hub alone decides the head and the open pull request: it no longer lists a start whose
   head was pushed over or whose pull request closed, and refuses its end. The comment command works unchanged beside it
   until the hub offers the action (the runner's `starts` answers `action` true, the hub's switch `ci_start_action`,
   turned on in the one activation): from then on no command starts anything, so the comments are not read at all and
   the action alone starts checks (`comments_end`); the repository is `seeding` meanwhile, so after the way back the
   first read marks the commands written until then handled and none applies (ADR-2032 S10, #3054). A command the poll
   of the activation still reads is dropped (`ci.order_dropped reason=start_action`), also one of another head; while
   the read of the action fails a new command waits unseen for the next poll. Before a command starts checks, and when a
   command of another head is read the first time, the controller reads the action afresh, at most once per poll
   (`comments_fresh`), since the runner's read rests after the hub answered `404`.
   A **rerun** (ADR-889, amendment of 2026-12-29; a member's in the runner's list `reruns`, a session's in
   `session_reruns`, which a controller from before `_known_run` does not read) takes the same way with its names marked
   (`AGAIN`): each named check that ended runs again under a new key whatever its end was, also a light one that failed
   or passed, a light one that never started starts, and an open one goes on. It counts only from the workgroup that
   bears the head's run (`StartIntent.wg`, else it ends `other_workgroup`); one that names a heavy check ends
   `unknown_check` (`_start_judged`).
   A **start of a pull request outside the core repositories** (ADR-4463, the runner's list `poll_only`, which an older
   controller does not read) names its workgroup, and like a rerun it counts only from the one that bears the head's
   run; else it ends `other_workgroup`, or `not_from_session` when no session of the platform created the pull request.
   The same list holds the starts an admin gave in a workgroup of a core repository they hold no grant in (`by_admin`).
   The ledger keeps that workgroup for each check the start ordered (`bearers`), and an ordered check starts only while
   the head is attributed to it (`_bearer_changed`). A start of a repository this controller does not serve it reports
   once (`_unserved`), which ends nothing: another controller may serve it.
   An **admin's start past the review rule** (ADR-4463, the runner's list `past_review`) takes the same way as a
   member's start and also counts only from the workgroup that bears the head's run. Once the hub confirmed
   it `taken`, each check it orders starts once without the head's Review 1, by the one rule of `Exemption`. Every other
   check of the head, a run under a changed definition, a retry, a rerun and any later order of the same check wait for
   the Review 1 as before, or for a new start of an admin. A pull request that closes, or gets a newer head, ends such a
   start for good at every stage before its check began, and so does a restart of the controller: such a start is live
   only in the memory of the controller that read it, and the ledger names it as revoked from its first note on (the
   rule of `StartIntent`, `_revoke`).
   **No start of ADR-4463 causes a read of facts at GitHub** (KONZEPT E-93; both lists above, `StartIntent.poll_only`):
   its head is not followed for it, and neither the definition nor the Review 1 comment is read for it (`PollOnly`).
   While the poll does not follow the head by itself, the start stays open and the hub shows it (`_start_lacks`,
   `head_not_synced`). On a head it follows, a check of such a start causes the transfer of the code (step 4) that a
   check of an ordinary start causes there, no other and no earlier one. The table of every call is in ADR-4463.
3. **Definition**: `.agent/ci.json` on the base branch of the pull request (`definition.parse`): the checks and their
   commands are those the base defines, so a change of the file in a pull request takes effect after its merge.
   Without the file nothing runs. A file that does not fit gets the status `error` on the context `agent/ci` with the
   JSON pointer of the problem. The file is read again on every poll for each head the controller follows
   (conditional requests): when the base changed it, the head's unfinished checks end (`superseded`, their statuses
   `error` "superseded by a changed .agent/ci.json on the base") and the head is checked again as a new one. The key
   of each check carries a digest of the definition (`Head.version`), so the runner never joins a check of an
   earlier definition. Statuses an earlier definition left on the head stay until its next head; the merge gate does
   not count them.
4. **Archive**: the head's tarball into the spool (`<spool>/<random>.tar.gz`, `AppGitHub.archive`), deleted when every
   check of the head has ended. Each check gets the status `pending` ("queued") and the head is audited `accepted`.
5. **Migration numbers** (HOT-54, `migrations.MigrationGate`): every open pull request of a base that declares
   `.agent/migrations.json` gets the status `agent/migrations` - also one refused in step 2, since this reads names
   and runs nothing.
6. **Release pull requests** (`_releases`, spec 16 section 18.2, stage R4): for each release rule `(head, base)` of
   the repository, when the complete list of step 1 holds no open pull request of exactly that pair from the
   repository's own branch (equal repository IDs; a fork's pull request does not count, one a person opened does),
   the controller asks GitHub how many commits the head branch has that the base branch lacks
   (`AppGitHub.ahead`) and, when there are any, opens the pull request itself through the app
   (`AppGitHub.open_release`, title `Release: <head> -> <base>`, `release_body`). It never merges, pushes or touches a
   fork; a missing branch opens nothing (`ci.release_branch_missing rule=<index>`, logged once until it changes). The
   next poll serves the new pull request by its release rule (step 2), under the fixed task. GitHub keeps at most one
   open pull request per head and base, so a restart or a second controller opens no duplicate; GitHub's refusal is
   counted and logged like every failed call (`call=release_compare`, `call=release_open`). What it opened it hands to
   the runner at once with its head (op `release`, `_register_release`, ADR-4675), so the hub keeps its state as that
   of every other pull request the platform created, and again on each poll until the hub has it (`opened`, in the
   ledger). One a person opened is not registered.

The image builds of branch heads (ADR-865) are no part of this controller any more: rule E-78 allows no build rule and
no registry token on a device; the build rules are root-signed records at the hub, which runs their loop, and the
registry token and the registry calls are the central executor's (ADR-538 section 4c). A configuration that still
names build rules or registries starts with the warning `ci.build_rules_ignored` and builds nothing (`repos.py`).

Every `TICK_S` seconds (`advance`), the controller first names its app to the runner (`announce`, op `app`: the slug
read once with `GET /app`), so the merge gate counts only the statuses of `<slug>[bot]`; then, for every check:

- **held** (ADR-655; ADR-902, "No CI before Review 1": on a pull request nothing
  starts before it, also not under the label `ci`; this replaces the light-check parts of step 2 above, which now only
  decide which checks are queued): a check of a head starts only once the defect-free Review 1 comment of that head
  exists: the
  runner's record of a `github.comment` of this device (`review`, asked once per tick while a check of the head is
  queued and the answer was no), else - a comment posted on another device - the pull request's comments at GitHub
  that the A38 guard's own check counts as the first run on that head (`AppGitHub.first_review`, at most once per
  `poll_seconds`; spec 16 section 18.6). Until then its status says "waiting for the defect-free Review 1 comment of
  this head" and it stays queued (`agent_ci_checks_held_total`); a runner or GitHub that does not answer holds it as
  well. A new head needs its own Review 1, or one the hub carried over to it (ADR-2930). The head of a release rule's
  pull request is not held (step 2): its commits were each reviewed in their own pull request.
- **queued**: started only while a CI VM of its cores (`cpus`) would start now (`capacity`, the device's admission):
  the controller takes a check only for capacity there is (spec 16 section 6.6); otherwise it waits
  (`agent_ci_checks_deferred_total`). Since ML-20 (spec 16 section 18.1a, `agent_runner.ci.placed`,
  `agent_hub.ciplace`) a check whose device has no room may run on another device of the workgroup with room: while the
  hub's switch `ci_check_anywhere` is on, `capacity` answers `elsewhere`, the controller names the head's download
  link and the area hands the check to the hub, which places it; the target's CI VM downloads the head from GitHub
  itself, so no copy of code passes the hub (ADR-631, addendum of 2026-12-12).
  A check that may start but does not is never a silent "queued": its status - and the aggregate's - names why and
  since when (`_wait`, `WAITS`, `agent_ci_checks_waiting_by_reason{reason}`): `no room for a 4-core CI VM on this
  device (memory) since 11:50 UTC` (`capacity` names what keeps the VM, `area.ROOM_REASONS`: `cpu`, `memory`, `disk`,
  `macos`, `turn`, `slot`, `image`; an older runner names nothing), `runner did not answer capacity in time`, `runner
  not reachable` or `runner refused capacity (<code>)`, and after a `check` call without an answer `runner did not
  answer check in time` or `runner not reachable`, `waiting for GitHub (quota)` (the head's archive could not be
  fetched: GitHub's kind of failure), `owner of the pull request not known yet`, or `an earlier pull request waits for
  room first` (the strict order below; behind an earlier head whose `capacity` the runner did not answer, the runner's
  reason under `runner`), `it was started for another workgroup than the one that bears the run now` (`owner`) or `the
  CI controller cannot write its ledger` (`ledger`, only a check an admin's start released). Another reason replaces the
  shown one only after `poll_seconds`, and an unchanged text is not posted again, so a waiting check costs GitHub one
  status per change. The check starts on the first tick on which `capacity` answers `fits`.
  Started (`check`, with a key of repository, pull request, head, digest of the definition and name, so a restarted
  controller joins a check that still runs, and with the head it checks -
  repository, pull request number, head SHA and base branch - which the runner gives the check's command as the
  environment `AGENT_CI_*`, ADR-817), its status says "running". When room is short, the heads go in the order of
  `priority_of` (ADR-817): the release pull requests first, then those whose title starts with "Unblocks develop" or
  that carry the label `unblocks-develop` (a repair of the target branch every other pull request waits for), then the
  rest; within one rank the head the controller accepted first (ADR-889; before, the head whose Review 1 comment came
  first). The order is strict: once a check of a head finds
  no room, no later head starts a check in that tick, so a smaller check never takes the room a larger one ahead of it
  waits for (the head's own other checks may start).
- **running**: `result`; once final, the status becomes `success` (`passed`), `failure` (`failed`, `timed_out`) or
  `error` (`cancelled`, `error`) with a short description (state, duration, counts of the summary) and the link of
  the head's page (`target`, below); the check is audited `ended` with the state, the reason, the cores, the duration
  and the VM. GitHub gets no line of the output, and nobody keeps the complete output (the hub stores no full log,
  ADR-080 addendum of 2026-12-12): the head's page shows the state, the counts and the size of the output. A check
  the runner no longer knows (`not_found`: it did not outlive a restart of the runner, which hands its checks over to
  the next one, `area`) ends `error` (`runner_restarted`) and is never repeated silently: the hub's schedule runs it
  again visibly (**again**).
- **again** (contracts/changes/CI-RETRY.md): the hub decides whether a check that ended `error` runs again and sends
  its schedule in the device state (`ci_retry`: the closed reasons of an infrastructure fault, the number of runs and
  the waits), which the runner hands over on every tick (`retry`, `_ask_retry`). A light check that ended `error` with
  a listed reason and ran fewer than `attempts` times is queued again under a new key after its wait (`_again`), its
  status `pending` "retry <n>/<attempts> after <reason>" - visibly, never silently; after the last run its `error`
  names the attempts. A run whose end the schedule does not count (`uncounted`: a restart of the runner cut it) uses up
  none of them, so no number of restarts leaves a check in `error`. While the schedule is not known the decision waits
  (`Run.awaiting`, `_judge`), also across a restart of the controller; on a draft the poll does not follow, a check only
  starts of ADR-4463 asked for then ends with its own error, from the ledger alone (`_judge_left`), and without a
  report where another pull request may have anything for the same name on the commit (`_sole`).
  `failure` (`failed`, `timed_out`: the command's own exit or time limit), `success` and `cancelled` never run again
  by themselves, and without the hub's schedule nothing does.

**An outdated head keeps nothing** (owner rule of 2026-12-10: only the current head of a pull request is checked): a
head that is superseded or whose pull request closed releases every check at once - a queued one never reaches the
runner, a started one is cancelled in the runner (`cancel`; the runner takes a check waiting for its VM out of the
device's queue, kills a running one's job and deletes its VM). A
cancel the runner does not take (`LinkDown`: it is away or restarts) is sent again every tick until it is taken or the
runner answers `not_found` (`cancels`, `_send_cancels`); it never counts as done before.

**The ledger** (`LEDGER`, `<spool>/open-heads.json`, mode 0600): after every poll and tick the controller writes, when
it changed, every head it follows with an open check (repository, number, head, digest of the definition, each open
check's name with the runner's check ID once it started, the link of its statuses, and which open checks post their
own status, were ordered by a command or were stopped, `Orphan`), the orphans not decided yet, the cancels the runner
has not taken, and the manual commands of step 2a (`orders`: the handled ones no complete read of the newest comments
has left out yet, by comment ID with head and names; `pending`: those not applied yet), and the hub's starts of step
2b whose end the hub has not confirmed (`starts`, by start ID with head, names, the end asked and the checks that
began since, `served`; an admin's start past the review rule always as revoked, `StartIntent`), what of an admin's
releases was spent (`past_review`, `Exemption`), what only starts of ADR-4463 asked for (`poll_only`), the queued
checks whose start got no answer (`unsure` of a head) and, for `LEFT_KEEP_S`, the last run of each check of a head or
definition it left (`left`: key, attempt, end and when; `left_runs`), and which pull requests reported which checks on
a commit (`parties`: a left retry decision posts its end only where nobody else did, `_sole`; written before the
report, which waits for it beside such a decision alone, `_vouched`). A restarted controller
reads it at its first poll or tick (`ci.ledger_loaded`): its cancels are sent again, its handled commands are never
applied again, its pending ones wait for their head again, the end of its starts is asked again, its heads become
orphans, and each poll decides on the orphans of a repository with the complete list of its open pull requests
(`_settle`): a closed pull request cancels the orphan's checks; a newer head (or a base that changed the definition)
cancels them and posts `error` "superseded by a newer head" (or by a changed definition) under the orphan's digest on
the contexts of its open checks and the aggregate, again until GitHub takes it, like the last word of a superseded head;
a head refused now cancels them and
posts `error` "stopped: the head is no longer checked" the same way; a head this start follows again under the same
definition takes its open checks back before any run is created (`_grow`, `_adopt`, `ci.orphan_resumed`): the started
ones keep their VMs and are not run twice, the queued ones queue again (`ci.orphan_ended number=<n> reason=<reason>`
for the others). A draft without the label `ci` is followed again for exactly that (step 2), so its ordered checks do
not stay `pending`; an orphan with paused light checks only (nothing started, nothing ordered, `Orphan.live`) does not
attribute such a draft: it stays in the ledger with its `attempts` until the label, ready for review or a command
attributes the head (then `_resume` restores them, so a stopped check restarts under its new key) or its pull request
closes, gets a newer head or is refused. A missing ledger is empty; one that does not fit is logged
(`ci.ledger_invalid`) and overwritten. A ledger without `orders` (written before #895) makes the first successful and
complete read of each repository's commands mark them handled without applying them (`seeding`,
`ci.orders_seeded`), so the deploy replays none; the repositories still seeding are kept in the ledger until their
first successful and complete read, also across further restarts. A read with a comment that cannot be judged
(`ci.order_unjudged comment=<id>`, once per comment) applies its judged commands but forgets no handled one and ends
no seeding; a seeding repository applies nothing from it.

Which of these statuses reach GitHub is the repository's setting `statuses` (`repos.py`, `aggregate.py`): the
statuses per check above on `agent/<name>` (`checks`), the aggregate of all checks of the head on `agent/ci` alone
(`aggregate`), or both (`both`, the default of the
transition). The aggregate is `pending` while a check waits for
Review 1, is queued or runs, `failure`/`error` as soon as one check ended other than `passed` (naming it), `pending`
"N light not started" while a light check of the definition has no run (`Head.unstarted`: a draft without the label
`ci` on which a command ran only one of them, until the next poll after it becomes ready), `success` only once every
check that ran passed and every light check of the definition has a run that passed (`Head.summary`), and `error`
"superseded by a newer head" when its head is superseded while a check was open or while its checks had ended but a
light check never ran (`_end_head`); any other superseded head whose checks had ended gets its final aggregate if
GitHub had not taken it, so a `failure` or `error` of its ended checks stays its last word. The own status
of a check follows the same rule: `error` for an open check, the final status GitHub had not taken for an ended one.
Each last word of a superseded head is posted again every tick until GitHub takes it (`leftovers`), so it does not
stay `pending`: at most `LEFTOVER_KEEP_S` (1 h) and `LEFTOVER_MAX` (200) of them, and one GitHub refuses for
good (`PERMANENT`: the commit is gone, or the client refuses its text, ADR-657) is dropped (`ci.leftover_dropped
reason=<expired|full|kind>`). A followed head that posts a status drops the one of its commit on the same context
(`_overtake`), and a restart loses them all. Where the same pull request is followed again on the same commit after a
restart and reports the context itself, its earlier turn posts no last word there (`_reported`). Where
another pull request reports the context on the same commit, a last word gives way to it and the other one's status is
posted again (`_yields`); no older `success` is posted over a `failure` GitHub took there (`settled`). The
link of a last word is the head's page, as for every status of a check.

Every status of a check, the aggregate and the `error` on `agent/ci` start with the digest of the definition they
belong to (`[<digest>] queued`, `definition.stamped`): the merge gate counts a `success` only under the digest of the
base's current file, and leaves out the statuses of an earlier definition.

A status that GitHub did not take is posted again on the next tick (the migration status on the next poll). The app
writes only statuses or check runs on the commit of a head and the release pull requests of step 6.

Where the repository's `reports` names check runs (`repos.py`), each "status" above is a check run of the same name and
text (`ci.github.AppGitHub.check_run`, ADR-4550). Which runs are the controller's own is kept in the spool beside the
ledger (`ci.check_runs`), and each poll ends every unfinished one that nothing above will end (`_tidy_runs`).

**The page of a head** (ADR-691): every head the controller accepts gets a run ID (`Head.run`, a new UUIDv7). Each
change of a check's state as its page shows it (`shown`: `held` while waiting for Review 1, `queued`, `running`, the
final state, `superseded`) is reported to the runner (`report`), which writes it as an encrypted event `ci.check` of
the head's task with `ref` = the run; the web shows these on the task's tab "CI" and on the head's page
`<task_url>?tab=ci&run=<run>` (`CiConfig.page`, `page_of`), with the log reference of each ended check (its size;
the hub stores no full log). Reports carry
names, states, closed reasons and times; never the command or a line of output (the runner adds a red check's masked
failure tail to its final event itself, ADR-080 clarification of 2026-12-16). A final report waits while the runner
still ends the check (`not_ready`: its summary and log reference are not taken yet), and the last reports of a head
that ended are asked again for up to
`ENDING_KEEP_S`. A report that fails changes no check and no status. Every status of a check - `agent/<name>` and the
aggregate `agent/ci`, in each setting of `statuses` - links to that page (`target`); once the runner answered that it
takes no reports (`unknown_op`), to the task, since the page would stay empty. The status of an invalid definition
(step 3, no checks) links to the task. These links carry the organization's current unique name (ADR-2813), which the
runner hands over with the schedule of every tick (`org_name`, `CiConfig.link`); a link already posted stays valid.

**The runner's link** (`_call`): every call of the runner is answered within `RUNNER_ANSWER_S` (5 s), `capacity`,
`check` and `pull` within `RUNNER_SLOW_ANSWER_S` (30 s, `SLOW_OPS`); a call without an answer by then counts as a
runner that does not answer (`LinkTimeout`, log `ci.link_timeout op=<op>`, `agent_ci_link_failures_total{op}`) and is
made again on a later tick or poll as when the runner is away, so one runner operation that hangs never stalls the loop
and the other heads. An audit row the runner does not take (away or no answer in time) is sent again on every tick
until it takes it (`unsent`, `_send_audits`; `ci.audit ... again=1`): a head whose `accepted` row failed gets it later,
not never; a row the runner refuses is refused for good. A pull request whose Review 1 (`_recorded`) or owner
(`attribute`) got no answer is taken again on every tick until one comes (`missed`, `_ask_missed`), so one slow answer
never leaves it without checks until a poll happens to meet a fast runner.

Metrics: `<textfile dir>/agent_ci.prom` every tick (`Metrics.render`), labels are closed codes only - no repository,
branch or person names: `agent_ci_heads_accepted_total`, `agent_ci_heads_refused_total{reason}`,
`agent_ci_definitions_invalid_total`, `agent_ci_checks_deferred_total`, `agent_ci_checks_held_total`,
`agent_ci_checks_ended_total{state}`, `agent_ci_release_pulls_total{outcome}` (`opened`, `branch_missing`),
`agent_ci_check_failures_total{stage}`, `agent_ci_github_errors_total{call}`, `agent_ci_link_failures_total{op}`,
`agent_ci_checks_waiting_by_reason{reason}` (`WAITS`), `agent_ci_checks_running`,
`agent_ci_checks_waiting`, `agent_ci_oldest_waiting_seconds`, `agent_ci_oldest_room_wait_seconds` (only checks
whose Review 1 comment was found, ADR-817),`agent_ci_poll_age_seconds`,
`agent_ci_pickup_seconds_{sum,count}` (queued -> started), `agent_ci_check_seconds_{sum,count}`,
`agent_ci_github_requests_total{type,endpoint,outcome}` (every GitHub request of the controller by the runner's
endpoint rule and outcome, `quota.Meter`, ADR-2032 S0); and
`agent_ci_build_info{commit}` (always 1), the commit the controller runs (`running_commit`: the
commit `install --source <commit>` built its program environment from; `unknown` when pip did not build the program
environment from a git commit: a checkout, an editable install, or a `--program` whose environment was built another
way). The first
log line of every start names the same commit, `ci.started commit=<sha>`, so a controller that an update left behind
on a device is seen in its log and in its metrics.

The controller never stores a token or the app key; its log lines carry IDs and codes only. The target of an audit row
is an opaque keyed ID of the head or check (`target_of`); only the controller's own log lines `ci.audit` and
`ci.audit_failed` (a failed call whose row the runner may still have taken) tie it to the pull request number.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.metadata
import json
import math
import os
import re
import secrets
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast

from cryptography.hazmat.primitives import hashes, hmac

from agent_runner import rlimits
from agent_runner.ci import aggregate, light
from agent_runner.ci.area import (
    ATTEMPTS_MAX,
    BACKOFF_MAX_S,
    CANCEL_REASONS,
    CHECK_ID,
    NOT_READY,
    ROOM_REASONS,
    SCHEDULE_REASON,
    SHA,
    TIME,
    Owner,
)
from agent_runner.ci.attribution import RELEASE_RULE, Attribution, Pulls, Refusal, attribute, release_attribution
from agent_runner.ci.bounds import LINK_WAIT_S
from agent_runner.ci.check_runs import MIXED, NEW, SAVED
from agent_runner.ci.definition import (
    NAME,
    PATH,
    Check,
    DefinitionError,
    deprecated,
    parse,
    stamped,
    version_in,
    version_of,
)
from agent_runner.ci.github import AWAITED, VENDOR_NAMES, Commands, GitHubUnavailable, Order, Pull
from agent_runner.ci.link import LinkDown, LinkRefused, LinkTimeout, LinkUnreached
from agent_runner.ci.migrations import MigrationGate
from agent_runner.ci.repos import CiConfig, OrgName, Repository, org_name_of
from agent_runner.ci.starts import WAITING
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7
from agent_runner.github import migration_numbers, quota
from agent_runner.install.release import COMMIT_RE
from agent_runner.metrics.textfile import Metric, render

TICK_S = 10.0
RUNNER_ANSWER_S = 5.0
"""How long the controller waits for the runner's answer to one call over the link (`Controller._call`): the
look-ups (`review`, `result`, `retry`), the writes into the runner's own records (`audit`, `report`, `cancel`, `app`)
have nothing to wait for. A call without an answer by then counts as the runner not answering (`LinkTimeout`) and is
made again on a later tick, so one runner operation that hangs never holds the loop (and the other heads) longer."""
RUNNER_SLOW_ANSWER_S = 30.0
"""The same for the calls that do real work before they answer (`SLOW_OPS`): `capacity` looks at the device's one
admission under its transaction (a CPU sample takes up to `admission.TOP_TIMEOUT_S`), `check` books the check under its
key before it answers, `pull` asks the hub for the links of other devices' sessions."""
SLOW_OPS = frozenset({"capacity", "check", "pull"})
MISSED_AT_ONCE = 16
"""The most missed pull requests one tick takes again (`Controller._ask_missed`), so a slow hub gets no more questions
about a Review 1 at once."""
WAIT_BEHIND, WAIT_ROOM, WAIT_RUNNER, WAIT_GITHUB, WAIT_OWNER = "behind", "room", "runner", "github", "owner"
WAIT_LEDGER = "ledger"
WAITS = (WAIT_BEHIND, WAIT_ROOM, WAIT_RUNNER, WAIT_GITHUB, WAIT_OWNER, WAIT_LEDGER)
"""Why a queued check that may start (its Review 1 comment is there, no label is missing) did not start on a tick
(`Run.waiting`, module docstring "queued"): a check of an earlier pull request waits for room first, the device has no
room for its VM, the runner does not answer or refuses the look, the head's archive is not there (GitHub), the head has
no owner or another one than the start was given for (`Controller._bearer_changed`), the ledger does not take an
admin's release (`Controller._spend`). Its status names it, and `agent_ci_checks_waiting_by_reason` counts it."""
AUDIT_UNSENT_MAX = 1000
"""At most this many audit rows the runner has not taken wait to be sent again (`Controller.unsent`); a new one drops
the oldest (`ci.audit_dropped`)."""
ARCHIVE_KEEP_S = 6 * 3600.0
LEFT_KEEP_S = 2 * 3600.0
"""How long the runs of a head or definition the controller left are remembered (`Controller.left_runs`): longer than
the runner joins an ended check of the same key (`area.KEEP_S`)."""
ENDING_KEEP_S = 900.0
"""How long the last reports of a head that ended are asked again (the runner keeps a check's log for up to 300 s)."""
UNJUDGED_KEEP_S = 300.0
"""How long the retry decision of an `error` end waits while the runner has no device state after its start
(`Run.awaiting`): the runner fetches its first device state within seconds of its start; one that has none after this
long is not coming back with it soon, so the end is judged as without a schedule (it stays `error`; a person's command
runs it again). An end `RUNNER_RESTARTED` waits without this limit."""
RUNNER_RESTARTED = "runner_restarted"
"""The end of a check that a restart of the runner cut (`area.RESTARTED`)."""
METRICS_FILE = "agent_ci.prom"
UNKNOWN_COMMIT = "unknown"
"""The commit of `ci.started` and `agent_ci_build_info` when the program environment named none (`running_commit`)."""
DEFINITION_CONTEXT = aggregate.CONTEXT
NEWER_HEAD = aggregate.SUPERSEDED
NEW_DEFINITION = f"superseded by a changed {PATH} on the base"
NOT_CHECKED = "stopped: the head is no longer checked"
"""The last word of a head of the ledger that is refused after a restart (`Controller._settle`): its checks are gone."""
NO_HEAVY = "stopped: heavy checks never run in the CI"
"""The last word of a heavy check an earlier controller had started or queued (`Controller._end_heavy`, ADR-4552)."""
EVENT = "pull_request"
HELD = aggregate.HELD
"""The pending status of a check held until its head's Review 1 comment exists (ADR-655)."""
HELD_RECORD = aggregate.HELD_RECORD
"""`HELD` of a head whose Review 1 the review records decide (`Head.records`): no comment counts there."""
STATUS_OF = {"passed": "success", "failed": "failure", "timed_out": "failure", "cancelled": "error", "error": "error"}
FINAL = frozenset(STATUS_OF)
ENDED_FOR_GOOD = frozenset({"passed", "failed", "timed_out"})
"""Ends of the check's own command: neither the retry schedule nor a command runs such a check again, only a member's
rerun (`runs_again`); a restarted controller restores such a run as ended (`Controller._new_run`)."""
PRIORITY_RELEASE, PRIORITY_UNBLOCKS, PRIORITY_OTHER = 0, 1, 2
"""The ranks of `priority_of`: a lower rank takes the room first (ADR-817)."""
UNBLOCKS_LABEL = "unblocks-develop"
UNBLOCKS_TITLE = re.compile(r"(?:[0-9a-f]{8} - )?unblocks develop\b", re.IGNORECASE)
"""A title that starts with "Unblocks develop", also behind the session prefix of CONTRIBUTING.md."""
CI_LABEL = "ci"
"""The label that lets the light checks of a draft start (ADR-889; GitHub keeps label names with their case, the
controller compares without it, as GitHub Actions does)."""
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
"""A full commit ID (`gated` of the ledger)."""
PAUSED = "waiting for the label ci or ready for review"
"""The pending status of a light check whose pull request became a draft without the label `ci` before it started."""
FORMER_HEAVY = "*"
"""How a controller from before ADR-4552 kept an order of the heavy checks in its ledger, alone or in front of a name:
read past (`_without_heavy`), since no order starts a heavy check any more."""
ALL_LIGHT = "+"
"""In `Head.orders`: a start the hub ordered itself (ADR-3419), so every check the head is followed with starts. No
check has this name, and it is resolved only against the definition the head is followed with (`orders_check`), also
after a restart, so a check the base made heavy meanwhile does not start. In front of a name it orders that check
alone (`pending_names`)."""
AGAIN = "!"
"""In front of a check name in `Head.orders`: a member's rerun, which runs the check again whatever its end was
(ADR-889, amendment of 2026-12-29). No check name begins with it."""
MARKS = (AGAIN, ALL_LIGHT)
"""What can stand in front of a check name in `Head.orders` to order it."""
SERVED = "-"
"""In front of a check name in `Controller.pending` and `Head.orders`: a run of the check that began since these orders
came fulfils them (`Controller._fulfilled`), so they start no other one while the head keeps its definition. A newer
order of the check takes the mark away (`Controller._add_pending`). In front of `AGAIN` and a name it says so of the
rerun alone, beside an open plain order (`open_names`). No check name begins with it."""
BY_RELEASE, BY_RECORD, BY_COMMENT = "release", "record", "comment"
"""What counts a head's Review 1 now (`Controller._review1`, `Head.reviewed_by`): its release rule, the hub's fresh
clean Review 1 record while the review records decide (docs/platform/pull-request-records.md, switch `records_decide`),
or a Review 1 comment - this device's record of it or GitHub's - while the comments decide."""
BY_GITHUB = "github"
"""`Controller._review1` of a head the controller does not follow while the comments decide: the gate reads GitHub's
Review 1 comment itself, as before the review records (`_gate_outcome`)."""
UNREAD_CODE = re.compile(r"^[a-z_]{1,32}$")
"""The form of the reasons the runner's `review` names, logged: for a hub answer it could not read (`unread`) and for
what the head's record is (`record`, `area.record_of`)."""
UNKNOWN_CHECK, OTHER_WORKGROUP, NOT_FROM_SESSION = "unknown_check", "other_workgroup", "not_from_session"
"""The reasons the controller refuses a hub's start with (`_start_end`): a name no check it follows the head with holds
(a heavy check of the definition is none of them, ADR-4552) or no name at all, a start of another workgroup than the one
that bears the head's run, and a start of a pull request no session of the platform created, whose checks nobody bears
(`_start_judged`)."""
NOT_SERVED = "repository_not_served"
"""What the controller reports of a start of a repository its configuration does not name (`_unserved`)."""
PULL_LEFT = "pull_request_left"
"""The end of an admin's start past the review rule that is revoked (`StartIntent.revoked`, `Controller._revoke`): for
good, also when the pull request comes back with the same head. The hub ends its open start with it whatever its records
say, and refuses it (`ended`) for one that has an end already, so either answer closes the matter."""
BYPASS_KEEP_S = 2 * 3600.0
"""How long the controller remembers an admin's start past the review rule the hub does not list, or whose end it never
confirmed (`StartIntent.since`), by the monotonic clock: longer than the hub keeps a start open
(`agent_hub.cistart.store.OPEN_FOR_S`, one hour), so a start that is forgotten can never be taken again. One the hub
still lists is never forgotten, nor is any while its list cannot be read."""
CLOCK_DRIFT = 1.002
"""How much faster this device's monotonic clock may run than the hub's says time passes (`_given`), so an age is never
taken for too short. A clock that is set right is slewed by at most 500 ppm - no fact of every time service but what
the runbook of the hub requires of both sides (`docs/platform/runbooks/hub-operation.md`: `chronyd` needs
`maxslewrate 500` for it) - and the two may be slewed in opposite directions: 1.0005 / 0.9995 is a little more than
1.001. The rest, as much again, is margin for how far the clocks themselves are off. A start of the last minute counts
as at most 0.12 seconds older by it."""
(HEAD_NOT_SYNCED,) = WAITING
"""What a start of ADR-4463 waits for of the poll (`Controller._start_lacks`): it does not follow the head by itself.
Reported to the hub, which shows it and keeps the start open."""
UNRELEASED = "a later start ended the admin's start past it"
"""Follows `HELD` and `HELD_RECORD` in the status of such a check (`Run.unreleased`)."""
RESTARTED = "a restart ended the admin's start: `pr ci-start --past-review`"
"""The same for a check whose start or release waited when the controller stopped (`Controller.cut`): what ended it, and
the command that gives it again. Behind `HELD` and the digest it fits GitHub's description of a status."""
KEY_CLOSED = "key_closed"
"""The runner's refusal of a `check` whose key it answered `joined` with nothing before (`Controller._reopen`)."""
ORDERS_SEEN_MAX = 10_000
"""At most this many handled manual commands are remembered (`Controller.seen`, `Controller.handled`), oldest out
first."""


def light_allowed(pull: Pull) -> bool:
    """Whether the light checks of the pull request's head may start (ADR-889 rules 1-3): it is not a draft, or it
    carries the label `ci`. Nothing starts a heavy check (ADR-4552)."""
    return not pull.draft or any(label.lower() == CI_LABEL for label in pull.labels)


def priority_of(pull: Pull, release: bool) -> int:
    """The rank of a head's checks when room is short (module docstring, "queued"): a release pull request, then a
    repair of the target branch, then every other. Title and labels decide only this order, never whether a check
    runs."""
    if release:
        return PRIORITY_RELEASE
    if UNBLOCKS_LABEL in pull.labels or UNBLOCKS_TITLE.match(pull.title):
        return PRIORITY_UNBLOCKS
    return PRIORITY_OTHER


STAMP_LEN = len(stamped("0" * 12, ""))
"""The characters `definition.stamped` puts in front of a status description."""


def fitted(text: str) -> str:
    """`text` cut so that it fits GitHub's description of a status behind the digest of `definition.stamped` (an
    ellipsis marks the cut)."""
    room = aggregate.DESCRIPTION_MAX - STAMP_LEN
    return text if len(text) <= room else text[: room - 1] + "…"


def clock_of(wall: float) -> str:
    """`HH:MM UTC` of a wall-clock time: the "since" of a waiting check's status."""
    return datetime.fromtimestamp(wall, UTC).strftime("%H:%M UTC")


def room_text(cpus: int, reason: str | None) -> str:
    """Why a check waits for room on the device (`WAIT_ROOM`), with what `capacity` named against its VM
    (`area.ROOM_REASONS`; an older runner names nothing)."""
    named = f" ({reason})" if reason in ROOM_REASONS else ""
    return f"no room for a {cpus}-core CI VM on this device{named}"


def runner_text(op: str, error: Exception) -> str:
    """Why a check waits for the runner (`WAIT_RUNNER`): it did not answer `op` in time (`LinkTimeout`), is not there
    (`LinkDown`), or refused `op` with a code (`LinkRefused`)."""
    if isinstance(error, LinkRefused):
        return f"runner refused {op} ({error.code})"
    if isinstance(error, LinkTimeout):
        return f"runner did not answer {op} in time"
    return "runner not reachable"


def github_text(kind: str | None) -> str:
    """Why a check waits for the head's archive from GitHub (`WAIT_GITHUB`): GitHub's quota (`rate_limited`), another
    failure of the last fetch by its kind, or no fetch yet. A spool that took no write is no failure of GitHub's and is
    named as what it is (`AppGitHub.archive`)."""
    if kind == "rate_limited":
        return "waiting for GitHub (quota)"
    if kind == "spool_unwritable":
        return "waiting for the device's disk to take the code"
    return f"waiting for GitHub ({kind or 'archive'})"


class Link(Protocol):
    async def call(self, op: str, **body: Any) -> dict[str, Any]: ...


class GitHub(Protocol):
    async def open_pulls(self, repository: Repository) -> list[Pull]: ...

    async def definition(self, repository: Repository, ref: str) -> bytes | None: ...

    async def first_review(self, repository: Repository, number: int, sha: str) -> bool: ...

    async def gate_started(self, repository: Repository, sha: str) -> bool: ...

    async def gate_due(self, repository: Repository, number: int, sha: str, draft: bool) -> bool: ...

    async def dispatch_gate(self, repository: Repository, number: int, ref: str) -> str: ...

    async def light_workflows(self, repository: Repository) -> tuple[str, ...] | None: ...

    async def first_review_at(self, repository: Repository, number: int, sha: str) -> float | None: ...

    async def light_started(self, repository: Repository, workflow: str, sha: str, since: float) -> bool: ...

    async def head_of(self, repository: Repository, number: int) -> str | None: ...

    async def workflow_inputs(self, repository: Repository, workflow: str, sha: str) -> frozenset[str] | None: ...

    async def dispatch_light(self, repository: Repository, workflow: str, ref: str, inputs: dict[str, str]) -> str: ...

    async def archive(self, repository: Repository, sha: str, target: Path) -> int: ...

    async def status(
        self,
        repository: Repository,
        sha: str,
        *,
        state: str,
        context: str,
        description: str,
        target_url: str | None = None,
        basis: str = NEW,
    ) -> None: ...

    async def ahead(self, repository: Repository, base: str, head: str) -> int | None: ...

    async def open_release(self, repository: Repository, head: str, base: str, *, title: str, body: str) -> int: ...


class CheckRuns(Protocol):
    """The check runs the controller created (`ci.github.AppGitHub`, ADR-4550)."""

    def open_runs(self, repository: Repository) -> list[tuple[str, str, str]]: ...

    def owed_end(self, repository: Repository, sha: str, context: str) -> Awaitable[None] | None: ...

    def red_runs(self, repository: Repository) -> list[tuple[str, str]]: ...

    def forget_run(self, repository: Repository, sha: str, context: str) -> None: ...

    def overtaken(self, repository: Repository, sha: str, context: str) -> bool: ...

    async def retire_run(self, repository: Repository, sha: str, context: str) -> None: ...

    async def tidy_runs(self, repository: Repository, shas: set[str]) -> None: ...


RUN_ENDED = "no result: this head is no longer checked"
"""The text of a check run that no followed pull request reports any more (`Controller._tidy_runs`)."""


def release_title(head: str, base: str) -> str:
    """The title of a release pull request the controller opens (module docstring step 6)."""
    return f"Release: {head} -> {base}"


def release_body(head: str, base: str, commits: int) -> str:
    """The text of a release pull request the controller opens: the commit count and the checklist of the release
    workflows it replaces (no personal names)."""
    target = "production" if base == "main" else base
    return "\n".join(
        [
            "## Automatic Release PR",
            "",
            f"This PR was opened by agent.dfx.swiss because {head} has commits that {base} lacks.",
            "",
            f"**Commits:** {commits} new commit(s)",
            "",
            "### Checklist",
            "- [ ] Review all changes",
            "- [ ] Verify CI passes",
            f"- [ ] Approve and merge when ready for {target}",
        ]
    )


@dataclass(frozen=True)
class Awaiting:
    """The retry decision of an `error` end that waits for the hub's schedule (`Run.awaiting`)."""

    since: float
    """When the end came (the controller's clock): after `UNJUDGED_KEEP_S` it is judged as without a schedule."""
    wall: float
    """The same moment on the wall clock (Unix seconds): the ledger keeps it, so a restart keeps the limit."""
    status: tuple[str, str]
    """The status of the end, `(state, description)`: posted once the end is judged final."""


@dataclass
class Run:
    """One check of a head."""

    check: Check
    queued_at: float
    check_id: str | None = None
    started_at: float | None = None
    cpus: int | None = None
    """The cores the runner reported for the started check (`check` answer): a former size name is read by the class of
    its device (16 on M5), so this - not `check.cpus`, the class sold's reading - is what its audit row records."""
    state: str = "queued"
    reason: str | None = None
    want: tuple[str, str] | None = None
    """The status to post: `(state, description)`."""
    posted: tuple[str, str] | None = None
    audited: bool = False
    reported: str | None = None
    """The state of the last report the runner took, `running+` once with its start (`Controller._report`, ADR-691)."""
    ready: bool = False
    """The runner answered `running` for the check: its VM is ready and the command began."""
    ordered: bool = False
    """A person's manual command named the check (ADR-889): a light one runs also on a draft without the label `ci`."""
    attempt: int = 0
    """How often the check was stopped before it ended (`Controller._pause`), queued again by the hub's retry schedule
    (`Controller._again`) or ordered again by a new command (`Controller._grow_runs`): part of its key
    from the first time on, so the runner never joins the earlier check again."""
    tries: int = 0
    """How often the hub's retry schedule queued the check again after an infrastructure fault that it counts
    (`Controller._again`); the run that follows is run `tries + 1` of the schedule's `attempts`."""
    not_before: float | None = None
    """A check the schedule queued again starts no earlier than this (the controller's clock)."""
    not_before_wall: float | None = None
    """The same moment on the wall clock (Unix seconds): the ledger keeps it, so a restart keeps the hub's wait."""
    awaiting: Awaiting | None = None
    """The retry decision of an `error` end that came while the hub's schedule was not known yet (the runner had no
    device state after its start, `retry` answered `not_ready`): the end itself is audited and counted at once
    (`Controller._take_end`), only whether the schedule runs the check again waits until the schedule, or its definite
    absence, is known, at most `UNJUDGED_KEEP_S` unless a restart of the runner cut the check (`Controller._judge`,
    Review 1 rounds 1 and 11 of #1061). The ledger
    keeps it (`ended`, `pending`), so a restart judges it instead of starting the check afresh."""
    final: bool = False
    """An `error` end judged for good (`_again`: the bound reached, a reason the schedule does not list, no schedule for
    the check): the schedule never runs the check again; the ledger keeps it with the reason (`ended`), and a
    restarted controller restores such a run as ended (`_new_run`: state `error`, the same status, no start), so no
    runner that forgot its key runs it afresh. A person's new command clears it (`_order_again`, `_new_run`) and runs
    the check anew under the next key."""
    again: tuple[str, int] | None = None
    """The reason of the end after which the hub's schedule queued the check again, and the schedule's `attempts`: its
    status "retry N/M after REASON" (`again_status`); the ledger keeps it, so a restart shows the same status."""
    waiting: tuple[str, str] | None = None
    """Why the queued check did not start on the last tick although it may (`WAITS`) and the text its status shows
    after "queued: " (`Controller._wait`); None while it is held (but for `held_wait`), paused, backs off or runs."""
    wait_since: float | None = None
    """Since when (wall clock) the check may start but waits; the status names it (`since HH:MM UTC`)."""
    wait_at: float | None = None
    """When (the controller's clock) the shown text of `waiting` last changed: another reason replaces it only a
    `poll_seconds` later, so a reason that changes on every tick posts no status on every tick (GitHub's budget)."""
    unsure: bool = False
    """The last `check` call of the queued check got no answer (`Controller._start`): the runner may run it already, so
    the call is made again under the same key."""
    held_wait: bool = False
    """`waiting` is the runner's reason of a held check whose Review 1 read the runner did not answer
    (`Controller._hold`): once the check is released, the reason is gone at once and its next wait counts anew."""
    unreleased: str | None = None
    """Why an admin's release that waited for this check ended without starting it: a later start gave the check another
    key (`UNRELEASED`, `Controller._next_key`), or the controller restarted (`RESTARTED`, `Controller.cut`). The status
    of the held check says so (`Controller._hold`)."""
    counted: tuple[str, str] | None = None
    """The status (`want`) `order` belongs to."""
    order: int = 0
    """The place of that status in the order in which the statuses of all checks arose (`Controller._order`)."""
    withheld: bool = False
    """The status is to be posted once more (`Controller._ask_again`), unless GitHub took a newer result of another pull
    request there (`Controller._replaced`)."""
    own: bool = False
    """The check had a status of its own before a restart (`Orphan.own`, `Ended`): it goes on with it also where the
    repository's `statuses` no longer names one, else that status would stay `pending` (`Head.says`), but only while no
    other pull request has anything for it on the commit (`Controller._may_say`)."""
    saved: bool = False
    """The result is one of an earlier start, restored from the ledger (`Controller._new_run`), until the check runs
    again (`Controller._next_key`): another controller may have reported since, so its reports give way to that one's
    (`AppGitHub.stand`)."""
    outdated: bool = False
    """The saved result is a `passed` that another controller's report overtook: the aggregate does not count it as
    passed (`Controller._outdate`)."""

    @property
    def suffix(self) -> str:
        """The end of the check's key in the runner: nothing for the first attempt, `#<n>` after `n` stops."""
        return f"#{self.attempt}" if self.attempt else ""

    @property
    def shown_state(self) -> str:
        """The state of the run for the aggregate and the head's page: an `error` end whose retry decision waits for
        the hub's schedule (`awaiting`) is not final yet, so it counts as `running` until it is judged."""
        return "running" if self.awaiting is not None else self.state


@dataclass
class Head:
    """The head of an open pull request the controller follows."""

    repository: Repository
    number: int
    sha: str
    attribution: Attribution | None
    runs: list[Run] = field(default_factory=list)
    run: str = field(default_factory=uuid7)
    """The run of the head on the platform (ADR-691): `ref` of its `ci.check` events and the key of its page; a new one
    for every head the controller accepts, also after a restart."""
    queued_at: str = ""
    """When the head's checks were queued (wall clock, `format_time`)."""
    archive: Path | None = None
    extra: list[tuple[str, str, str]] = field(default_factory=list)
    """Statuses of other contexts still to post: `(context, state, description)`."""
    invalid: bool = False
    """The base's definition is invalid: the head reports the reason on `agent/ci` (`extra`, `Controller._reported`)."""
    definition: bytes | None = None
    """The base's `.agent/ci.json` the checks come from (None: the base has none)."""
    reviewed: bool = False
    """The head's Review 1 counted at the last answer of `Controller._review1`; its checks start only
    when the answer before the start counts it (ADR-655, ADR-902)."""
    review_read_at: float | None = None
    """When GitHub's comments of the pull request were last read for the head's Review 1 comment."""
    summary_posted: tuple[str, str] | None = None
    """The aggregate status (`aggregate.aggregate`) GitHub took last for this head."""
    base_ref: str = ""
    """The pull request's base branch; the check's command gets it as `AGENT_CI_BASE_REF` (ADR-817)."""
    priority: int = PRIORITY_OTHER
    """The rank of the head's checks when room is short (`priority_of`)."""
    reviewed_at: float | None = None
    """When the controller found the head's Review 1 comment (its clock)."""
    passed: frozenset[str] = frozenset()
    """The checks whose hold an admin's start passed over (`Exemption`, ADR-4463), as of the last tick or order: they
    start without the head's Review 1, which counts as missing everywhere else."""
    reviewed_by: str | None = None
    """What counted the head's Review 1 at the last answer of `Controller._review1` (`BY_RELEASE`, `BY_RECORD`,
    `BY_COMMENT`), None while it is held; `reviewed` says the same. Nothing that starts something relies on it: a
    queued check and the gate ask `_review1` again, which asks the runner afresh every time; only a comment the comment
    rule counted stays counted while the runner's answer names the comment rule."""
    records: bool = False
    """The last answer of the runner's `review` named the review records as the rule of the head's Review 1
    (`Controller._review1`): a held check then waits for a clean Review 1 record, not for a comment (`held_text`)."""
    accepted_at: float = 0.0
    """When the controller accepted the head (its clock); within a rank the earlier goes first."""
    checks: tuple[Check, ...] = ()
    """Every light check of the base's definition; `runs` holds those started for the head (`Controller._grow`). A heavy
    check of the definition is left out where the head is accepted (`Controller._accept`), so no order, rule, retry or
    restart reaches one (ADR-4552)."""
    light: bool = True
    """The pull request is not a draft or carries the label `ci` (`light_allowed`), or its head is `recorded`, as of
    the last poll."""
    recorded: bool = False
    """The light checks of this head started from its clean Review 1 record on a draft without the label `ci`
    (`Controller._recorded`); kept for the head until the draft gets the label or leaves draft."""
    orders: set[str] = field(default_factory=set)
    """Check names a person's manual command ordered that have no run yet (`AGAIN` in front of one that runs again
    whatever its end was)."""
    unanswered: set[str] = field(default_factory=set)
    """The orders of checks whose state the runner did not answer: of a running one, or of one whose start got no answer
    (`Run.unsure`), which may have ended there already (`pending_names`, `_handled`)."""
    started: bool = False
    """The head got its first run: it was audited `accepted` and counted."""
    archive_error: str | None = None
    """The kind of GitHub's failure (`GitHubUnavailable.kind`) of the last fetch of the head's archive that failed,
    None once one succeeded: a queued check without the archive names it (`WAIT_GITHUB`)."""
    whole: bool = False
    """The aggregate went to GitHub before a restart (`Orphan.whole`), or waited with a retry decision the head took
    over (`Ended`): it goes on also where the repository's `statuses` no longer names it, as `Run.own` does (`sums`)."""

    def says(self, run: Run) -> bool:
        """Whether the check's own status goes to GitHub."""
        return self.repository.per_check or run.own

    @property
    def sums(self) -> bool:
        """Whether the aggregate of the head's checks goes to GitHub."""
        return bool(self.runs) and (self.repository.aggregated or self.whole)

    @property
    def order(self) -> tuple[int, float]:
        """The key of the order in which the heads' queued checks take free room (module docstring, "queued")."""
        return self.priority, self.accepted_at

    def held(self, run: Run) -> bool:
        """A queued check waits for the head's Review 1 comment (ADR-655, ADR-902: no CI before Review 1, light checks
        included; a release rule's head counts as reviewed from its acceptance), but one an admin's start ordered past
        the review rule (`passed`)."""
        return run.state == "queued" and not self.reviewed and run.check.name not in self.passed

    @property
    def held_text(self) -> str:
        """The pending status of a held check of the head: what its Review 1 waits for (`HELD_RECORD` while the review
        records decide, else `HELD`)."""
        return HELD_RECORD if self.records else HELD

    def paused(self, run: Run) -> bool:
        """A queued check of a pull request that is a draft without the label `ci` again (ADR-889 rule 1); one a
        person's manual command named is not paused, also when the hub's schedule runs it again. A head whose checks
        only its Review 1 record starts (`recorded`) is such a draft again once the comments decide."""
        unlabelled = not self.light or (self.recorded and self.reviewed_by == BY_COMMENT)
        return run.state == "queued" and not run.ordered and unlabelled

    def facts(self) -> dict[str, Any]:
        """The head as the runner gives it to a check's command (`AGENT_CI_*`, `area.head_env`)."""
        return {"repo": self.repository.repo, "number": self.number, "sha": self.sha, "base_ref": self.base_ref}

    @property
    def done(self) -> bool:
        return all(run.state in FINAL and run.awaiting is None for run in self.runs)

    @property
    def version(self) -> str:
        """The digest of `definition` (`definition.version_of`): part of each check's key, so a changed definition
        never joins a check of the earlier one in the runner, and in front of each status description of the head."""
        return version_of(self.definition)

    def unstarted(self) -> tuple[str, ...]:
        """The light checks of the definition that have no run for the head: a draft without the label `ci` queues
        none (ADR-889 rule 1), also while a manual command runs another one on it."""
        known = {run.check.name for run in self.runs}
        return tuple(check.name for check in self.checks if check.name not in known)

    def summary(self) -> tuple[str, str]:
        """The aggregate status of the head's checks (`aggregate.aggregate`). It stands for every light check of the
        definition: while one has no run (`unstarted`), checks that all passed leave it `pending`, so `agent/ci`
        `success` never covers a light check that did not run - the merge gate takes that `success` for every required
        check (`merge.AGGREGATE`; post-merge Review 2 of #889). A pending aggregate whose queued check waits although
        it may start names why, as that check's own status does (`Run.waiting`, the first such check in the order of
        the definition): "0 of 2 running, 2 queued: no room for a 4-core CI VM on this device (memory) since 11:50
        UTC"."""
        held = any(self.held(run) for run in self.runs)
        checks = [(run.check.name, aggregate.OUTDATED if run.outdated else run.shown_state) for run in self.runs]
        state, description = aggregate.aggregate(checks, held=held, records=self.records)
        unstarted = self.unstarted()
        if state == "success" and unstarted:
            return "pending", aggregate.shorten(f"{description}; {len(unstarted)} light not started: {PAUSED}")
        # a held head's checks wait only for the runner that did not answer the read of their Review 1 (`WAIT_RUNNER`,
        # `Controller._hold`), so the held aggregate names that reason alone; a check held otherwise drops its wait.
        # Only a queued check has a `waiting`: `_wait` sets it on a queued check alone, and every start and end clears
        # it (`_start`, `_take_end`); the cancels of `_end_head` end every check of the head, so its aggregate is not
        # pending.
        why = next((run.waiting[1] for run in self.runs if run.waiting is not None), None)
        if state == "pending" and why is not None:
            return state, fitted(f"{description}: {why}")
        return state, description

    def basis(self, state: str) -> str:
        """What the aggregate `state` of the head's checks rests on (`check_runs.NEW`, `MIXED`, `SAVED`): a success on
        saved results as soon as one check is saved, a negative one on those that did not pass, a pending one on
        all."""
        saved = [run for run in self.runs if run.saved]
        if not saved:
            return NEW
        if state not in ("success", "pending"):
            bad = [run for run in self.runs if run.outdated or run.shown_state not in aggregate.OPEN | {"passed"}]
            return SAVED if all(run.saved for run in bad) else MIXED
        return SAVED if state == "success" or len(saved) == len(self.runs) else MIXED


LEFTOVER_KEEP_S = 3600.0
"""How long a last status of a superseded head is posted again at most (`Controller._flush`). Not `ENDING_KEEP_S`:
that bounds asking the runner for the reports of an ended head (by the runner's keep of a check's log); this bounds
posting a status to GitHub, which also ends at GitHub's permanent refusal (`PERMANENT`) or once a followed head posts a
new status on the same commit and context (`Controller._overtake`)."""
LEFTOVER_MAX = 200
"""At most this many leftovers wait; a new one drops the oldest."""
PERMANENT = frozenset({"not_found", "unprocessable", "gone", VENDOR_NAMES})
"""Refusals that a later post does not change (the commit is gone, GitHub refuses the status for good, or the client
refuses its text, ADR-657)."""
ANSWER_LOST = frozenset({"server_error", "unreachable", "invalid_response"})
"""Failures of an opening after which the pull request may stand at GitHub (`Controller._releases`)."""
ReleaseRule = tuple[str, str, str]
"""A release rule of a repository: its key, the head and the base branch."""
RELEASE_WAIT_S = 5.0
RELEASE_WAIT_MAX_S = 3600.0
"""The first and the longest wait before the hub is asked again for a release pull request it did not take
(`Controller._register_release`), doubled in between, as for every other registration
(`agent_runner.contexts.checkpoint.retry_delay`)."""


@dataclass(frozen=True)
class Leftover:
    """The last status of an ended turn of a head that GitHub has not taken yet (`Controller._flush`)."""

    repository: Repository
    sha: str
    context: str
    state: str
    description: str
    link: str | None
    since: float
    """When the head was superseded (the controller's clock)."""
    number: int | None = None
    """The pull request whose last word this is, when this start of the controller followed it; None for the `error` of
    a turn of before a restart, which stands for no result here."""
    order: int = 0
    """The place of a check's result in the order of all statuses (`Controller._order`); 0 for every other last word."""
    note: str = NEW_DEFINITION
    """Why its turn ended: the text of the `error` posted in its place (`Controller._as_error`)."""
    party: int = 0
    """The pull request whose last word this is, followed by this start or not: the ledger names it on the commit before
    the word is posted (`Controller._vouched`)."""
    alone: bool = False
    """Posted only where nobody else has anything for the context (`Controller._alone`), asked with every post: the end
    of a left retry decision, and one on a status the repository's `statuses` no longer names."""
    basis: str = NEW
    """What the word rests on (`check_runs.NEW`, `MIXED`, `SAVED`)."""

    @property
    def place(self) -> tuple[str, str, str]:
        """Where it is posted: repository, commit and context."""
        return self.repository.key, self.sha, self.context

    def beside(self, other: Leftover) -> bool:
        """Whether both are statuses of the same commit and context."""
        return self.place == other.place


LEDGER = "open-heads.json"
"""The controller's ledger in its spool (`Controller._save_ledger`): the heads with open checks and the cancels the
runner has not taken yet, so a restart forgets neither (module docstring, "The ledger")."""
VERSION = re.compile(r"[0-9a-f]{12}")
"""A digest of a definition (`definition.version_of`)."""


@dataclass(frozen=True)
class Orphan:
    """A head with open checks that an earlier start of the controller followed (`LEDGER`): until this start ends it
    (`Controller._settle`) or hands it to its head (`Controller._adopt`), it holds what that start knew - the digest of
    its definition, each check's name with the runner's check ID once it started, and the link of its statuses; and of
    its open checks those that post their own status `agent/<name>` (`own`, `Repository.per_check`; an older controller
    named the heavy ones in every setting), those a person's manual
    command named (`ordered`) and how often each was stopped (`attempts`, `Run.attempt`). A ledger of an older start
    without the last three reads as empty."""

    repo: str
    number: int
    sha: str
    version: str
    checks: tuple[tuple[str, str | None], ...]
    link: str | None = None
    own: tuple[str, ...] = ()
    ordered: tuple[str, ...] = ()
    attempts: tuple[tuple[str, int], ...] = ()
    queued_at: str = ""
    """When the earlier start queued the head's checks (`Head.queued_at`, `area.TIME`): a resumed head reports it again
    (`Controller._resume`), so its page keeps one run; empty in a ledger of an older start."""
    tries: tuple[tuple[str, int], ...] = ()
    """How often the hub's retry schedule queued each open check again (`Run.tries`), so a restart keeps the bound."""
    waits: tuple[tuple[str, float], ...] = ()
    """Until when (wall clock, Unix seconds) each check the schedule queued again waits (`Run.not_before_wall`), so a
    restart keeps the hub's backoff."""
    again: tuple[tuple[str, str, int], ...] = ()
    """Each check the schedule queued again with the reason of its end and the schedule's `attempts` (`Run.again`), so a
    restart shows the same "retry N/M after REASON"."""
    unsure: tuple[str, ...] = ()
    """Each queued check whose start got no answer (`Run.unsure`): the runner may run it, or have ended it, already."""
    whole: bool = False
    """The aggregate of the head goes to GitHub (`Head.sums`): it goes on also where the repository's `statuses` no
    longer names it (`Head.whole`), as `own` says it of a check's own status."""
    carried: tuple[str, ...] = ()
    """Those of `own` whose status the repository's `statuses` named no longer when the entry was written: the head only
    went on with it from before a restart (`Run.own`). Where it is still not named, the end of the head stands back
    there for another pull request on the commit, as that head did (`Controller._may_say`, `_end_orphan`). Absent in a
    ledger without one."""

    @property
    def live(self) -> bool:
        """An open check that this start must follow: one that started (its VM runs), or one a command ordered (it
        runs also on a draft without the label `ci`); not a paused light check."""
        return any(check_id is not None or name in self.ordered for name, check_id in self.checks)

    def entry(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "number": self.number,
            "sha": self.sha,
            "version": self.version,
            "checks": dict(self.checks),
            "link": self.link,
            "own": list(self.own),
            "ordered": list(self.ordered),
            "attempts": dict(self.attempts),
            "queued_at": self.queued_at,
            **({"tries": dict(self.tries)} if self.tries else {}),  # only a head the schedule queued again
            **({"waits": dict(self.waits)} if self.waits else {}),
            **({"again": {name: [reason, of] for name, reason, of in self.again}} if self.again else {}),
            **({"unsure": list(self.unsure)} if self.unsure else {}),
            **({"whole": True} if self.whole else {}),
            **({"carried": list(self.carried)} if self.carried else {}),
        }


def _names_of(value: object) -> tuple[str, ...] | None:
    """A list of check names of a ledger entry, None when it does not fit."""
    if not isinstance(value, list) or not all(isinstance(name, str) and NAME.fullmatch(name) for name in value):
        return None
    return tuple(value)


def _attempts_of(value: object) -> tuple[tuple[str, int], ...] | None:
    """The `attempts` of a ledger entry (check name -> a positive count), None when it does not fit."""
    if not isinstance(value, dict):
        return None
    pairs = tuple(value.items())
    for name, count in pairs:
        if NAME.fullmatch(name) is None or not isinstance(count, int) or isinstance(count, bool) or count < 1:
            return None
    return pairs


def _waits_of(value: object) -> tuple[tuple[str, float], ...] | None:
    """The `waits` of a ledger entry (check name -> Unix seconds, finite and not negative), None when it does not
    fit."""
    if not isinstance(value, dict):
        return None
    pairs: list[tuple[str, float]] = []
    for name, until in value.items():
        if NAME.fullmatch(name) is None or not isinstance(until, int | float) or isinstance(until, bool):
            return None
        if not math.isfinite(until) or until < 0:
            return None
        pairs.append((name, float(until)))
    return tuple(pairs)


def _again_of(value: object) -> tuple[tuple[str, str, int], ...] | None:
    """The `again` of a ledger entry (check name -> [reason, attempts]), None when it does not fit."""
    if not isinstance(value, dict):
        return None
    found: list[tuple[str, str, int]] = []
    for name, pair in value.items():
        if NAME.fullmatch(name) is None or not isinstance(pair, list) or len(pair) != 2:
            return None
        reason, of = pair
        if not isinstance(reason, str) or SCHEDULE_REASON.fullmatch(reason) is None:
            return None
        if not isinstance(of, int) or isinstance(of, bool) or not 1 <= of <= ATTEMPTS_MAX:
            return None
        found.append((name, reason, of))
    return tuple(found)


def parties_of(value: object) -> tuple[tuple[str, str], dict[int, set[str]]] | None:
    """An entry of the ledger's `parties`, `[repository key, commit, [[number, [check names]], ...]]`; None when it does
    not fit."""
    if not isinstance(value, list) or len(value) != 3 or not isinstance(value[2], list):
        return None
    repo, sha, listed = value
    if not isinstance(repo, str) or not isinstance(sha, str) or SHA_RE.fullmatch(sha) is None:
        return None
    found: dict[int, set[str]] = {}
    for pair in listed:
        if not isinstance(pair, list) or len(pair) != 2 or type(pair[0]) is not int or pair[0] < 0:
            return None
        names = _names_of(pair[1])
        if names is None:
            return None
        found[pair[0]] = set(names)
    return (repo, sha), found


def orphan_of(value: object) -> Orphan | None:
    """An entry of the ledger's `heads`, None when it does not fit."""
    if not isinstance(value, dict):
        return None
    repo, number, sha, version, checks, link = (
        value.get(key) for key in ("repo", "number", "sha", "version", "checks", "link")
    )
    own, ordered = _names_of(value.get("own", [])), _names_of(value.get("ordered", []))
    attempts = _attempts_of(value.get("attempts", {}))
    tries = _attempts_of(value.get("tries", {}))  # absent in a ledger of an older start
    waits = _waits_of(value.get("waits", {}))
    again = _again_of(value.get("again", {}))
    unsure, carried = _names_of(value.get("unsure", [])), _names_of(value.get("carried", []))
    queued_at, whole = value.get("queued_at", ""), value.get("whole", False)
    if own is None or ordered is None or attempts is None or tries is None or waits is None or again is None:
        return None
    if unsure is None or not isinstance(queued_at, str) or not (queued_at == "" or TIME.fullmatch(queued_at)):
        return None
    if (
        carried is None
        or not isinstance(repo, str)
        or not isinstance(number, int)
        or isinstance(number, bool)
        or number < 1
        or not isinstance(sha, str)
        or SHA.fullmatch(sha) is None
        or not isinstance(version, str)
        or VERSION.fullmatch(version) is None
        or not isinstance(checks, dict)
        or not checks
        or not (link is None or isinstance(link, str))
        or not isinstance(whole, bool)
    ):
        return None
    pairs: list[tuple[str, str | None]] = []
    for name, check_id in checks.items():
        known = check_id is None or (isinstance(check_id, str) and CHECK_ID.fullmatch(check_id) is not None)
        if NAME.fullmatch(name) is None or not known:
            return None
        pairs.append((name, check_id))
    kept = (own, ordered, attempts, queued_at, tries, waits, again, unsure, whole, carried)
    return Orphan(repo, number, sha, version, tuple(pairs), link, *kept)


def check_named(context: str) -> str | None:
    """The check whose own status `context` is; None for the aggregate."""
    return None if context == aggregate.CONTEXT else context.removeprefix("agent/")


EndedKey = tuple[str, int, str, str, str]
"""An ended run of the ledger (`Controller.ended_runs`): repository key, pull request number, head SHA, digest of the
definition and check name."""
Ended = tuple[int, str, int, bool, str | None, str | None, float | None, bool, bool, bool]
"""What the ledger keeps of an ended run: its attempt (`Run.attempt`), end state, the schedule's count (`Run.tries`),
whether its `error` was judged for good (`Run.final`), the reason of the end (`Run.reason`), the description of
the status the end owes (`Run.want`, whether GitHub took it or not; of an end whose retry decision waits, the status of
the end) and, while that decision waits for the hub's schedule, when the end came on the wall clock (`pending`,
`Run.awaiting`), whether a command had ordered the check (`Run.ordered`), whether its own status goes to GitHub
(`Repository.per_check`; an older controller posted a heavy check's in every setting) and whether the aggregate that
waits for the decision does (`Repository.aggregated`). Both are those of the time of the end, so a status a repository
no longer asks for gets its last word all the same, also where a head takes the decision over (`Run.own`, `Head.whole`).
Without `pending` they say that no such last word stands: GitHub has not taken it yet, or a left decision ended without
one, for another pull request has the same commit (`Controller._withheld`)."""

Command = tuple[str, int, str, tuple[str, ...]]
"""A manual command of the ledger (`Controller.handled`, `Controller.pending`): repository key, pull request number,
head SHA and the check names (`ALL_LIGHT` for every light one, in front of a name for this check alone, `AGAIN` in
front of a name that runs again; none in a handled command that named no check). A pending one also holds the checks a
run fulfilled it for (`SERVED`)."""


def _named(name: object) -> bool:
    """Whether `name` fits as a name of a `Command`."""
    if not isinstance(name, str):
        return False
    if name.startswith(SERVED):
        bare = name.removeprefix(SERVED).removeprefix(AGAIN)
    else:
        bare = name[1:] if name.startswith(MARKS) else name
    return name == ALL_LIGHT or NAME.fullmatch(bare) is not None


def _without_heavy(names: object) -> object:
    """The names of an order of the ledger (`pending`, `bearers`, `past_review`, `poll_only`) without those an earlier
    controller kept for heavy checks (`FORMER_HEAVY`), so the light ones beside them still count."""
    if not isinstance(names, list):
        return names
    return [name for name in names if not (isinstance(name, str) and name.startswith(FORMER_HEAVY))]


def command_of(value: object) -> Command | None:
    """An entry of the ledger's `orders` or `pending` (without its comment ID), None when it does not fit."""
    if not isinstance(value, dict):
        return None
    repo, number, sha, names = (value.get(key) for key in ("repo", "number", "sha", "names"))
    if (
        not isinstance(repo, str)
        or not isinstance(number, int)
        or isinstance(number, bool)
        or number < 1
        or not isinstance(sha, str)
        or SHA.fullmatch(sha) is None
        or not isinstance(names, list)
        or not all(_named(name) for name in names)
    ):
        return None
    return repo.lower(), number, sha, tuple(names)


def orders_check(check: Check, orders: set[str] | frozenset[str]) -> bool:
    """Whether a manual start (`Head.orders`: a command's names) orders `check`, one the head is followed with: a check
    it names; a start the hub ordered itself (`ALL_LIGHT`, ADR-3419) orders every one. The one rule of the comment
    command (`_grow_runs`) and of the hub's starts (`_start_end`). A rerun orders the checks it names
    (`runs_again`)."""
    return check.name in orders or _by_hub(check, orders) or runs_again(check, orders)


def _by_hub(check: Check, orders: set[str] | frozenset[str]) -> bool:
    """Whether an order of the hub's own covers `check`: every light check, or it alone."""
    return ALL_LIGHT in orders or ALL_LIGHT + check.name in orders


def pending_names(check: Check, orders: set[str] | frozenset[str]) -> set[str]:
    """How the orders of `check` stay pending on their own (`Head.unanswered`), each with what it allows: a plain name,
    a rerun with `AGAIN`, and an order of the hub's own with `ALL_LIGHT`. A rerun a run fulfilled keeps its mark."""
    found = {name for name in (check.name, AGAIN + check.name, SERVED + AGAIN + check.name) if name in orders}
    if _by_hub(check, orders):
        found.add(ALL_LIGHT + check.name)
    return found


def open_names(name: str, orders: set[str]) -> set[str]:
    """The orders as far as no run of the check `name` fulfilled them: none once one did (`SERVED`), all but its rerun
    when a run fulfilled that alone (`SERVED` and `AGAIN`)."""
    if SERVED + name in orders:
        return set()
    return orders - {AGAIN + name} if SERVED + AGAIN + name in orders else orders


def runs_again(check: Check, orders: set[str] | frozenset[str]) -> bool:
    """Whether a member's rerun (`AGAIN`) names `check`: then it runs again whatever its end was."""
    return AGAIN + check.name in orders


START_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
"""A hub's start ID, a UUIDv7 (`agent_runner.ci.starts.START_ID`)."""
NOBODY = "00000000-0000-7000-8000-000000000000"
"""The workgroup of `Controller.bearers` for a check whose order named none where it had to
(`Controller._bear_nobody`): the form of a workgroup's ID, which the ledger reads, and the ID of none."""
START_ENDS = ("taken", UNKNOWN_CHECK, OTHER_WORKGROUP, NOT_FROM_SESSION, PULL_LEFT)
"""What the controller asks the hub to end a start with (`StartIntent.end`)."""


@dataclass
class StartIntent:
    """A hub's start the controller read whose end the hub has not confirmed yet (`Controller.start_intents`, step 2b
    of the module docstring): `(repository key, number, head sha, names)` as the hub stored them (`ALL_LIGHT` for a
    start the hub ordered itself), and the end asked of the hub (`START_ENDS`) once the head is
    followed under its definition (None until then). `member`: the hub listed the named start as a member's own; a
    ledger from before the list `automatic` does not say it. `wg`: the workgroup of a member's rerun, whose names all
    begin with `AGAIN`, of an admin's start past the review rule, or of any start of a pull request outside the core
    repositories; None for every other start, for which the hub itself knows the workgroup. `served`: the checks it
    orders that began afresh since `taken` was asked (`Controller._fulfilled`), so once the hub confirms the end it
    starts them no second time. `past`: an admin's start that passes over the head's missing Review 1 for the checks it
    orders (ADR-4463), and `version` the definition it was judged with, known once its end `taken` was asked: under
    another one it releases nothing (`Exemption`). `poll_only`: the hub refused such a start before ADR-4463, so it
    causes no read of GitHub (`Controller._start_lacks`, KONZEPT E-93). `core`: the hub said that such a start, which
    names no workgroup, is an admin's of a core repository, whose workgroup it judged itself. The ledger of a controller
    from before that word holds such starts without either (`unplaced`): nothing says for whom they may run, so the
    hub's list places them anew (`Controller._place_start`), and a confirmed `taken` of one it no longer lists starts
    nothing.

    **The rule of a `past` start: it is live only in the memory of the controller that read it, and there only until
    something speaks against it; everywhere else it is revoked.** A revoked one (`revoked`) releases and orders nothing
    and is ended `PULL_LEFT` at the hub, for good. `Controller._revoke` alone revokes, whenever the controller cannot
    prove that the start still stands: its pull request left its head, the start is older than what this controller
    itself saw of that head without a break (`Controller._stands`), the checks of its base changed while its end was not
    confirmed, or the hub refused that end. The ledger never says that one is live: `entry` writes it as revoked from
    the first note on, before `taken` is asked, so no write that fails later can lose a revocation, and a restarted
    controller (`start_intent_of`), an older one and a record of an older form all find it revoked. `since`: when this
    controller noted it or read it from the ledger (monotonic clock, never written); it is remembered until the hub's
    last word or `BYPASS_KEEP_S`, also while the hub's page does not show it (`Controller._starts`)."""

    repo: str
    number: int
    sha: str
    names: tuple[str, ...]
    end: str | None = None
    member: bool = False
    wg: str | None = None
    served: tuple[str, ...] = ()
    past: bool = False
    version: str | None = None
    poll_only: bool = False
    since: float = 0.0
    core: bool = False

    @property
    def unplaced(self) -> bool:
        """A start of ADR-4463 that names no workgroup and that no hub called one of a core repository (`core`)."""
        return self.poll_only and not self.past and self.wg is None and not self.core

    @property
    def revoked(self) -> bool:
        """The start past the review rule releases nothing any more, whatever the hub answers."""
        return self.end == PULL_LEFT

    @property
    def unsure(self) -> bool:
        """Nothing says yet whether the named start is a member's or one the hub ordered itself."""
        return bool(self.names) and ALL_LIGHT not in self.names and not self.member

    def entry(self, ident: str) -> dict[str, Any]:
        """The ledger's entry (`starts`); `end` only once it was asked, `member` only where it is known. An admin's
        start past the review rule is always written as revoked (the rule above)."""
        found: dict[str, Any] = {"id": ident, "repo": self.repo, "number": self.number, "sha": self.sha}
        found["names"] = list(self.names)
        if self.past:
            return {**found, "end": PULL_LEFT, "member": True, "wg": self.wg, "past": True}
        if self.end is not None:
            found["end"] = self.end
        if self.member:
            found["member"] = True
        if self.wg is not None:
            found["wg"] = self.wg
        if self.served:
            found["served"] = list(self.served)
        if self.poll_only:
            found["poll_only"] = True
        if self.core:
            found["core"] = True
        return found


def _given(age: object, asked: float) -> float | None:
    """The earliest moment, by this controller's monotonic clock, at which the hub can have taken a start that was `age`
    milliseconds old when the hub answered: the controller asked at `asked`, and the hub answered no earlier. No wall
    clock of this device is read, and a device that slept counts the start as older, never as younger. The hub counts
    the age by a clock nobody sets back (`agent_hub.cistart.age`). None when the answer says no age: an older hub or
    runner, or a hub that started again since it took the start."""
    if not isinstance(age, int) or isinstance(age, bool) or age < 0:
        return None
    return asked - age / 1000.0 * CLOCK_DRIFT


def start_intent_of(value: object) -> tuple[str, StartIntent] | None:
    """An entry of the ledger's `starts`, None when it does not fit. A refusal an older controller judged by names whose
    origin nothing said (`StartIntent.unsure`) counts as not asked yet: the hub lists the start only while it recorded
    no end of it, and then the start is judged again (`Controller._start_judged`), else it is dropped. A start without a
    name, which an older controller asked `taken` for because it meant every heavy check, is refused (ADR-4552). An
    admin's start past the review rule is revoked, whatever an older controller wrote of it (`StartIntent`)."""
    if not isinstance(value, dict):
        return None
    ident, end = value.get("id"), value.get("end")
    found = command_of(value)
    if found is None or not isinstance(ident, str) or START_ID.fullmatch(ident) is None:
        return None
    wg = value.get("wg")
    named = wg is None or (isinstance(wg, str) and START_ID.fullmatch(wg) is not None)
    if not named or (end is not None and end not in START_ENDS):
        return None
    again, past = any(name.startswith(AGAIN) for name in found[3]), value.get("past") is True
    if (again and past) or ((again or past) and wg is None):
        return None  # a rerun and an admin's start past the review rule always name their workgroup
    began = value.get("served")
    names = began if isinstance(began, list) else []
    served = tuple(name for name in names if isinstance(name, str) and NAME.fullmatch(name))
    if past:
        return ident, StartIntent(*found, PULL_LEFT, member=True, wg=wg, past=True, poll_only=True)
    member, polled = value.get("member") is True, value.get("poll_only") is True
    core = polled and wg is None and value.get("core") is True
    intent = StartIntent(*found, end=end, member=member, wg=wg, served=served, poll_only=polled, core=core)
    if intent.unsure and intent.end == UNKNOWN_CHECK:
        intent.end = None
    if not intent.names and intent.end == "taken":
        intent.end = UNKNOWN_CHECK
    return ident, intent


@dataclass
class PollOnly:
    """What only starts of ADR-4463 asked for on the head `sha` (`Controller.poll_only`): none of it causes a read of
    facts at GitHub that the poll would not make without them (KONZEPT E-93). `orders` are their pending orders, `runs`
    the checks queued for them alone. A command, an ordinary start, or the head's own light checks take a check out.
    `ordered` are the checks whose run counts as ordered (`Run.ordered`) by them alone, whoever queued it: the label
    `ci` queues a light check, and such a start orders it then (`Controller._order_run`)."""

    sha: str
    orders: set[str] = field(default_factory=set)
    runs: set[str] = field(default_factory=set)
    ordered: set[str] = field(default_factory=set)

    def covers(self, name: str) -> bool:
        """Whether the pending order `name` is one of theirs, or a mark that orders nothing (`SERVED`)."""
        return name.startswith(SERVED) or name in self.orders

    def entry(self, key: tuple[str, int]) -> dict[str, Any]:
        """The ledger's entry (`poll_only`); `ordered` only where there is one, as in a ledger of an older start.
        `scoped`: a controller wrote it that compares the workgroup of every start outside the core repositories
        (`Controller._load_marks`)."""
        found = {"repo": key[0], "number": key[1], "sha": self.sha, "scoped": True}
        ordered = {"ordered": sorted(self.ordered)} if self.ordered else {}
        return {**found, "orders": sorted(self.orders), "runs": sorted(self.runs), **ordered}


def poll_only_of(value: object) -> tuple[tuple[str, int], PollOnly] | None:
    """An entry of the ledger's `poll_only`, None when it does not fit."""
    if not isinstance(value, dict):
        return None
    orders = command_of({**value, "names": _without_heavy(value.get("orders"))})
    runs, ordered = _names_of(value.get("runs")), _names_of(value.get("ordered", []))
    if orders is None or runs is None or ordered is None:
        return None
    return orders[:2], PollOnly(orders[2], set(orders[3]), set(runs), set(ordered))


@dataclass
class Exemption:
    """The checks of one head whose missing Review 1 an admin's starts passed over (`Controller.past_review`, ADR-4463):
    of the head `sha` under the definition `version` the starts were judged with, for the workgroup `wg` they were given
    in.

    **The rule: a release starts one check under one key, once, and never moves.** Each ordered check is in one of three
    places, and only goes from one to the next:

    1. `given`: its order still waits in `Controller.pending` (`Controller._exempt`).
    2. `runs`: the order was applied by a poll (`Controller._apply_exempt`), or the run was about to fulfil it on a tick
       before that (`Controller._bind_release`); the release belongs to the queued run of exactly this `Run.attempt`.
       Starts of the admin that wait for the same check are one release: its next start spends them all.
    3. `sent`: it is spent. `Controller._spend` writes this key into the ledger before the start goes to the runner; a
       ledger that cannot be written sends nothing, and a start that never left (`LinkUnreached`) gives the release back
       (`Controller._unspend`). All that is left is to ask the runner for the same key while
       its answer is missing (`Run.unsure`), also after a restart: whether a check runs or ran under it (`joined`,
       `Controller._ask_spent`), never to start one again. The answer, whatever it is, removes the entry; none there
       means the release is lost, since nothing says whether its check ran.

    **A release that was not spent lives only in the memory of the controller** (`given`, `runs`), like the start it
    comes from (`StartIntent`): the ledger names it as ended (`entry`), so a restart, an older controller or a write
    that fails after the pull request left never brings it back. Only `sent` outlives a restart, since it starts
    nothing.

    A new key of the check ends what is here for its earlier key (`Controller._next_key`, `_new_run`): the hub's own
    retry, a rerun and every other later start wait for the Review 1 or for a new start of an admin."""

    sha: str
    wg: str
    version: str
    given: set[str]
    runs: dict[str, int] = field(default_factory=dict)
    sent: dict[str, int] = field(default_factory=dict)

    def asked(self, run: Run) -> bool:
        """The release was spent on this key and the runner has not answered: the same key is asked again."""
        return run.unsure and self.sent.get(run.check.name) == run.attempt

    def releases(self, run: Run) -> bool:
        """The queued run may start without the Review 1."""
        name = run.check.name
        return name in self.given or self.runs.get(name) == run.attempt or self.asked(run)

    def drop(self, name: str) -> None:
        """The check gets another key, or its spent one was answered; a waiting order keeps its release."""
        self.runs.pop(name, None)
        self.sent.pop(name, None)

    def entry(self, key: tuple[str, int]) -> dict[str, Any]:
        """The ledger's entry (`past_review`): what was spent (`sent`), and as `ended` the checks whose release waits,
        which a restart ends. `given` and `runs` stand empty for an older controller, which would release them."""
        found = {"repo": key[0], "number": key[1], "sha": self.sha, "wg": self.wg, "version": self.version}
        return {**found, "given": [], "runs": {}, "sent": dict(self.sent), "ended": sorted({*self.given, *self.runs})}


def exemption_of(value: object) -> tuple[tuple[str, int], Exemption, set[str]] | None:
    """An entry of the ledger's `past_review`, None when it does not fit: what was spent, and the checks whose release
    waited when the ledger was written, which are over (`Exemption`). An older controller wrote those as `given` and
    `runs`."""
    if not isinstance(value, dict):
        return None
    given, ended = (
        command_of({**value, "names": _without_heavy(names)}) for names in (value.get("given"), value.get("ended", []))
    )
    runs, sent = value.get("runs"), value.get("sent")
    wg, version = value.get("wg"), value.get("version")
    if given is None or ended is None or not isinstance(runs, dict) or not isinstance(sent, dict):
        return None
    if not isinstance(wg, str) or not isinstance(version, str):
        return None
    if START_ID.fullmatch(wg) is None or VERSION.fullmatch(version) is None:
        return None
    waited = {*given[3], *runs, *ended[3]}
    named = all(NAME.fullmatch(name) for name in {*waited, *sent})
    # the first run of a check has the attempt 0, unlike the counts `_attempts_of` reads; `type` leaves a boolean out
    if not named or not all(type(attempt) is int and attempt >= 0 for attempt in [*runs.values(), *sent.values()]):
        return None
    return given[:2], Exemption(given[2], wg, version, set(), sent=sent), waited


def _direct_url() -> str | None:
    """`direct_url.json` of the installed distribution (PEP 610), None without the distribution or the file."""
    from agent_runner.ci.install import DISTRIBUTION  # noqa: PLC0415 - install's constants, not its code at import

    try:
        return importlib.metadata.distribution(DISTRIBUTION).read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return None


def running_commit(read: Callable[[], str | None] = _direct_url) -> str:
    """The commit the controller runs, for `ci.started` and `agent_ci_build_info` (module docstring, "Metrics").

    `install --source <commit>` builds the program environment with `pip install 'dfx-agent[platform] @
    git+<url>@<commit>'`, and pip records that commit in the distribution's `direct_url.json` (`vcs_info.commit_id`,
    PEP 610). The record of install (`/var/db/agent-ci/install.json`) is root's alone, so the controller's account
    reads the environment's own note instead. `UNKNOWN_COMMIT` when pip did not build the program environment from a
    git commit: a checkout, an editable install, or a `--program` whose environment was built another way."""
    try:
        data = json.loads(read() or "null")
    except ValueError:
        return UNKNOWN_COMMIT
    vcs = data.get("vcs_info") if isinstance(data, dict) else None
    commit = vcs.get("commit_id") if isinstance(vcs, dict) and vcs.get("vcs") == "git" else None
    text = commit.lower() if isinstance(commit, str) else ""
    return text if COMMIT_RE.fullmatch(text) else UNKNOWN_COMMIT


@dataclass
class Metrics:
    accepted: int = 0
    invalid: int = 0
    deferred: int = 0
    held: int = 0
    refused: Counter[str] = field(default_factory=Counter)
    ended: Counter[str] = field(default_factory=Counter)
    releases: Counter[str] = field(default_factory=Counter)
    failures: Counter[str] = field(default_factory=Counter)
    github: Counter[str] = field(default_factory=Counter)
    link: Counter[str] = field(default_factory=Counter)
    """Calls of the runner's link without an answer (`LinkDown`: not there; `LinkTimeout`: not in time), by op."""
    pickup: list[float] = field(default_factory=lambda: [0.0, 0.0])
    duration: list[float] = field(default_factory=lambda: [0.0, 0.0])
    commit: str = UNKNOWN_COMMIT
    """The commit the controller runs (`running_commit`), the label of `agent_ci_build_info`."""
    polled_at: float | None = None
    started_at: float | None = None
    """When the controller started (its clock): before its first complete poll the poll age counts from here, so a
    controller that never completes one shows a growing age, not 0 (ADR-817, `ci-controller-polls-failing`)."""
    requests: quota.Meter = field(default_factory=quota.Meter)
    """The meter of the controller's GitHub clients (`ci.github.AppGitHub.meter`, `main` hands it over; ADR-2032 S0):
    its requests by type of work, endpoint and outcome, `agent_ci_github_requests_total`, kept for the controller's
    life whatever client made them."""

    @staticmethod
    def observe(pair: list[float], seconds: float) -> None:
        pair[0] += max(0.0, seconds)
        pair[1] += 1

    def render(self, heads: Sequence[Head], now: float) -> str:
        def counter(name: str, text: str, label: str | None, values: Mapping[str, int] | int) -> Metric:
            metric = Metric(name, "counter", text)
            if isinstance(values, int):
                metric.add((), values)
            else:
                for key, value in sorted(values.items()):
                    metric.add(((str(label), key),), value)
            return metric

        def gauge(name: str, text: str, value: float) -> Metric:
            metric = Metric(name, "gauge", text)
            metric.add((), value)
            return metric

        runs = [run for head in heads for run in head.runs]
        waiting = [run for run in runs if run.state == "queued"]
        oldest = max((now - run.queued_at for run in waiting), default=0.0)
        # ADR-817: only checks that may start wait for room - every check once its head's Review 1
        # comment was found (ADR-902), counted from the later of its queueing and the finding. A held or paused check
        # waits for the review or the label, not for the platform; one the hub's schedule queued again waits out its
        # backoff (`Run.not_before`) and counts only from its end (Review 2 of #1061: the alert of ci-queue.yaml).
        room = max(
            (
                now
                - max(
                    run.queued_at,
                    head.reviewed_at if head.reviewed_at is not None else run.queued_at,
                    run.not_before if run.not_before is not None else run.queued_at,
                )
                for head in heads
                for run in head.runs
                if run.state == "queued"
                and not head.held(run)
                and not head.paused(run)
                and (run.not_before is None or now >= run.not_before)
            ),
            default=0.0,
        )
        since = self.polled_at if self.polled_at is not None else self.started_at
        age = 0.0 if since is None else now - since
        build_info = Metric("agent_ci_build_info", "gauge", "The commit the controller runs (unknown: not recorded).")
        build_info.add((("commit", self.commit),), 1)
        by_reason = Metric(
            "agent_ci_checks_waiting_by_reason",
            "gauge",
            "Queued checks that may start but did not on the last tick, by why (closed codes).",
        )
        why = Counter(run.waiting[0] for run in waiting if run.waiting is not None)
        for reason in WAITS:
            by_reason.add((("reason", reason),), why[reason])
        metrics = [
            build_info,
            counter("agent_ci_heads_accepted_total", "Pull request heads whose checks run.", None, self.accepted),
            counter("agent_ci_heads_refused_total", "Heads not checked, by reason.", "reason", self.refused),
            counter("agent_ci_definitions_invalid_total", f"Heads with an invalid {PATH}.", None, self.invalid),
            counter("agent_ci_checks_deferred_total", "Ticks a queued check waited for capacity.", None, self.deferred),
            counter(
                "agent_ci_checks_held_total", "Ticks a queued check waited for the Review 1 comment.", None, self.held
            ),
            counter("agent_ci_checks_ended_total", "Checks that ended, by state.", "state", self.ended),
            counter(
                "agent_ci_release_pulls_total",
                "Release pull requests opened, and polls a release rule found a branch missing.",
                "outcome",
                self.releases,
            ),
            counter("agent_ci_check_failures_total", "Checks not started, by stage.", "stage", self.failures),
            counter("agent_ci_github_errors_total", "Calls at GitHub that failed, by call.", "call", self.github),
            counter(
                "agent_ci_link_failures_total",
                "Calls of the runner without an answer (not there or not in time), by operation.",
                "op",
                self.link,
            ),
            by_reason,
            gauge("agent_ci_checks_running", "Checks running in a CI VM.", sum(run.state == "running" for run in runs)),
            gauge("agent_ci_checks_waiting", "Checks queued for capacity.", len(waiting)),
            gauge("agent_ci_oldest_waiting_seconds", "Age of the oldest queued check.", round(oldest, 3)),
            gauge(
                "agent_ci_oldest_room_wait_seconds",
                "How long the oldest check whose Review 1 comment was found has waited for room.",
                round(room, 3),
            ),
            gauge("agent_ci_poll_age_seconds", "Seconds since the last complete poll.", round(age, 3)),
        ]
        for name, text, pair in (
            ("agent_ci_pickup_seconds", "From queueing a check to its start.", self.pickup),
            ("agent_ci_check_seconds", "From a check's start to its end.", self.duration),
        ):
            metrics.append(counter(f"{name}_sum", text, None, 0))
            metrics[-1].samples = [((), round(pair[0], 3))]
            metrics.append(counter(f"{name}_count", text, None, int(pair[1])))
        requests = Metric(
            "agent_ci_github_requests_total",
            "counter",
            "GitHub requests of the controller by type of work, endpoint and outcome (ADR-2032 S0).",
        )
        for (kind, endpoint, outcome), value in sorted(self.requests.calls.items()):
            requests.add((("type", kind), ("endpoint", endpoint), ("outcome", outcome)), value)
        metrics.append(requests)
        return render(metrics)


def _keyed_digest(key: bytes, text: str) -> str:
    """HMAC-SHA-256 of `text` under `key` in hex, with the platform's one crypto library (04-crypto.md)."""
    mac = hmac.HMAC(key, hashes.SHA256())
    mac.update(text.encode())
    return mac.finalize().hex()


def target_of(key: bytes, repository: str, number: int, sha: str, name: str | None = None) -> str:
    """The audit target of a head (`ci:<24 hex>`) or of one of its checks (`ci:<24 hex>:<8 hex>`): HMAC-SHA-256 under
    the controller's own random key (`Controller.audit_key`, kept in memory only), so the hub learns no repository,
    pull request number, commit or check name. The controller's log lines `ci.audit` and `ci.audit_failed` name the
    target next to the pull request number (no repository: log lines carry IDs and codes only)."""
    head = f"{repository}#{number}@{sha}"
    target = "ci:" + _keyed_digest(key, head)[:24]
    if name is None:
        return target
    return target + ":" + _keyed_digest(key, f"{head}/{name}")[:8]


def again_status(run: Run) -> tuple[str, str]:
    """The status of a check the hub's schedule queued again (`Run.again`): `pending` "retry N/M after REASON"."""
    reason, attempts = run.again or ("unknown", run.tries + 1)
    return "pending", f"retry {run.tries + 1}/{attempts} after {reason}"


def describe(state: str, reason: str | None, duration_ms: int, summary: object) -> str:
    """The status description of a final check (no output of the check)."""
    seconds = max(0, duration_ms // 1000)
    took = f"{seconds // 60}m{seconds % 60:02d}s"
    text = {
        "passed": f"passed in {took}",
        "failed": f"failed in {took}",
        "timed_out": f"timed out after {took}",
        "cancelled": f"cancelled ({reason or 'stopped'})",
        "error": f"error ({reason or 'unknown'})",
    }[state]
    if isinstance(summary, dict):
        counts = [
            f"{value} {word}"
            for word in ("passed", "failed", "skipped", "errors")
            if isinstance(value := summary.get(word), int) and not isinstance(value, bool)
        ]
        if counts:
            text += ": " + ", ".join(counts)
    return text


@dataclass
class RunnerPulls:
    """The `Pulls` port over the runner's `pull` (pull requests a session of the platform created), naming the
    repository's organization so the runner asks the hub only in that organization's workgroups."""

    link: Link
    config: CiConfig

    async def find(self, repo: str, number: int, pull_id: int | None = None) -> Owner | None:
        """`pull_id`, GitHub's ID of the pull request, goes along only where known (`area.Area.pull`); the link's
        request keeps its own `id`."""
        repository = self.config.repository(repo)
        more: dict[str, Any] = {} if repository is None else {"org_id": repository.org_id}
        if pull_id is not None:
            more["pull_id"] = pull_id
        answer = await self.link.call("pull", repo=repo, number=number, **more)
        value = answer.get("owner")
        if not isinstance(value, dict):
            return None
        ids = [value.get(key) for key in ("org_id", "wg_id", "task_id", "session_id")]
        texts = [ident for ident in ids if isinstance(ident, str)]
        return Owner(*texts) if len(texts) == len(ids) else None


@dataclass
class BoundedLink:
    """The runner's link as the controller calls it (`Controller._call`): every call within its time."""

    control: Controller

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        return await self.control._call(op, **body)


@dataclass
class Controller:
    config: CiConfig
    link: Link
    github: GitHub
    log: Callable[[str], None]
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    heads: dict[tuple[str, int], Head] = field(default_factory=dict)
    refused: dict[tuple[str, int], str] = field(default_factory=dict)
    """Heads not checked: `(repository key, number)` -> head SHA (audited when it is refused, and not again while
    the entry names that head; the entries live in memory only)."""
    unattributed: set[tuple[str, int]] = field(default_factory=set)
    """Pull requests without an owner yet that are asked again until `LINK_WAIT_S` (logged once)."""
    missing: set[tuple[str, str, str]] = field(default_factory=set)
    """Release rules `(repository key, head, base)` whose branch was missing at the last look (logged once)."""
    opened: dict[ReleaseRule, int] = field(default_factory=dict)
    """Release rule -> the number of the pull request this controller opened for it that the hub does not keep yet
    (`_register_release`); 0 after an opening whose answer was lost, until the next list shows what came of it. Kept in
    the ledger, so a restart registers it as well."""
    release_waits: dict[tuple[ReleaseRule, int], tuple[int, float]] = field(default_factory=dict)
    """Per rule and number of such a pull request: how often its registration failed and when (`clock`) it is asked
    again. In memory only, so a restart asks at once."""
    metrics: Metrics = field(default_factory=Metrics)
    migrations: MigrationGate | None = None
    """Step 5 of the module docstring (None: not checked)."""
    audit_key: bytes = field(default_factory=lambda: secrets.token_bytes(32), repr=False)
    """The key of the audit targets (`target_of`), new with every start of the controller."""
    app: Callable[[], Awaitable[str]] | None = None
    """Reads the app's slug at GitHub (`AppGitHub.app_slug`) for `announce` (None: the runner gets no app named)."""
    slug: str | None = None
    leftovers: list[Leftover] = field(default_factory=list)
    """The last words of superseded heads (a check's own status or the aggregate) that GitHub has not taken yet, posted
    again every tick (`_flush`); in memory only, so a restart loses them."""
    orders: int = 0
    """How many statuses of checks arose so far (`_order`)."""
    settled: dict[tuple[str, str, str], tuple[int, bool]] = field(default_factory=dict)
    """By place (`Leftover.place`) a followed head reports or a last word waits for: the order (`_order`) of the newest
    `failure` GitHub took there, and whether it is still the newest status. Until GitHub takes a `success`, whatever
    ends or goes there, nobody posts an older `success` once more (`_taken`, `_ask_again`)."""
    fallen: dict[tuple[str, str, str], dict[int, int]] = field(default_factory=dict)
    """By place as in `settled`, per pull request: the order (`_order`) of the newest `failure` or `error` a check
    reported there, also when GitHub refused it and it gave way. No `success` older than one of them is posted as a last
    word (`_fell`: `_yields`, `_overtake`, `_outlived`)."""
    reports: bool = True
    """The runner takes reports (`_report`); False once it answered `unknown_op` (an older runner)."""
    ending: list[tuple[Head, float]] = field(default_factory=list)
    """Heads that ended with reports the runner has not taken yet, and since when (`advance` asks again)."""
    commands: Callable[[Repository], Awaitable[Commands]] | None = None
    """Reads the manual commands of a repository (`AppGitHub.orders`, ADR-889; None: no manual start)."""
    runs: CheckRuns | None = None
    """The check runs of the repositories that report them (`_tidy_runs`; None: statuses only)."""
    budgets: Any = None
    """Reports the App's GitHub budgets to the hub's shared view in a background task of its own (`ci.budgets.Budgets.
    run`, started by `serve`, ADR-1051), so no tick waits for the runner or the hub; None: not reported."""
    seen: dict[int, None] = field(default_factory=dict)
    """The comments of manual commands already handled (at most `ORDERS_SEEN_MAX`); those of `handled` also after a
    restart."""
    dropped: dict[int, None] = field(default_factory=dict)
    """Comments of manual commands that named no current head when they were read (logged once, at most
    `ORDERS_SEEN_MAX`): read again on every poll, so one whose head is listed later still applies."""
    unjudged: dict[int | None, None] = field(default_factory=dict)
    """Comments the read of the commands could not judge (`Commands.unjudged`, logged once, at most
    `ORDERS_SEEN_MAX`; None: every comment without a numeric ID)."""
    seeding: set[str] = field(default_factory=set)
    """Repositories whose next successful and complete read of the commands only marks them handled (`_orders`,
    `_reconcile`): set when the ledger was written by a start without `orders`, so the first start after the deploy of
    #900 replays no command. Kept in the ledger (`seeding`) until each repository's first successful and complete read,
    so a restart before it seeds still; an incomplete read applies nothing for such a repository."""
    handled: dict[int, Command] = field(default_factory=dict)
    """Comment ID -> the manual command it holds, for every handled command no complete read of the newest comments
    has left out yet (at most `ORDERS_SEEN_MAX`): kept in the ledger, so a restart never applies one again
    (ADR-889)."""
    pending: dict[tuple[str, int], tuple[str, set[str]]] = field(default_factory=dict)
    """Manual commands not applied to a followed head yet: `(repository key, number)` -> `(head sha, names)`; kept in
    the ledger."""
    starts_on: bool = True
    """The runner reads the hub's starts (`_read_starts`); False once it answers `unknown_op` (an older runner)."""
    comments_end: bool | None = False
    """Whether the comment command ended (module docstring, step 2b), set by each poll's `_read_starts`: True while the
    hub offers the start of checks as an action - a new command is then handled and starts nothing; None while that
    read failed - a new command then waits unseen for the next poll, so it never starts while the action may be on;
    False while the hub does not offer it, the runner relays no `action` or is older - the command works as before."""
    comments_fresh: bool = False
    """Whether this poll's `comments_end` comes from a fresh read (`_read_starts` with `fresh`): `_orders` reads afresh
    once per poll, and only when a new command would start checks or a command of another head is read the first
    time, since the runner's read rests for `OFF_S` of `agent_runner.ci.starts` after the hub answered that the action
    does not exist."""
    start_intents: dict[str, StartIntent] = field(default_factory=dict)
    """Start ID -> a hub's start whose end the hub has not confirmed yet (`_starts`, at most `ORDERS_SEEN_MAX`, oldest
    out first, but never an admin's past the review rule, `_keep`); kept in the ledger (`starts`), so a restart asks its
    end again instead of taking it anew."""
    past_review: dict[tuple[str, int], Exemption] = field(default_factory=dict)
    """`(repository key, number)` -> the checks of its one head whose missing Review 1 an admin's start passed over
    (`_pass_over`, ADR-4463, at most `ORDERS_SEEN_MAX`, oldest out first); of the ledger only what was spent
    (`Exemption`), dropped with the head (`_revoke_left`, `_end_head`)."""
    cut: dict[tuple[str, int], tuple[str, set[str]]] = field(default_factory=dict)
    """`(repository key, number)` -> `(head sha, checks)`: what admins' starts past the review rule ordered and the
    controller's stop ended: the releases that waited, and the noted starts, whose `taken` the hub may hold although
    nothing ran. They release nothing; the status of the held check names the restart and the command that gives the
    start again (`RESTARTED`, `_new_run`)."""
    stood: dict[str, tuple[float, dict[int, tuple[str, float]]]] = field(default_factory=dict)
    """Repository key -> when the last list of its open pull requests came, and for each of them its head and the last
    moment this controller did not know it there: the last list without it, or its own first poll (`began`). Only a
    start past the review rule the hub took after that moment stands (`_stands`). Never written to the ledger: a write
    that fails would lose what was seen."""
    began: float | None = None
    """When the first poll of this start of the controller began (`stood`)."""
    poll_only: dict[tuple[str, int], PollOnly] = field(default_factory=dict)
    """`(repository key, number)` -> what only starts of ADR-4463 asked for on its head (`PollOnly`); kept in the
    ledger, dropped with the head."""
    unfollowed: dict[tuple[str, int], str] = field(default_factory=dict)
    """`(repository key, number)` -> the head the last poll read and did not follow, for a draft whose light checks may
    not start or because GitHub or the runner did not answer: a start of ADR-4463 waits for it (`_start_lacks`)."""
    missed: dict[tuple[str, int], tuple[Repository, Pull]] = field(default_factory=dict)
    """`(repository key, number)` -> the pull request whose Review 1 or owner the runner did not answer for (`_pull`),
    the one asked longest ago first: the ticks ask again (`_ask_missed`) until an answer comes or the repository's next
    list of open pull requests replaces it."""
    asking_missed: bool = False
    """`_ask_missed` runs: its `pull` waits only `answer_s` (`_call`)."""
    foreseen: dict[tuple[str, int], bool | None] = field(default_factory=dict)
    """What the runner answered `_ask_missed` about the Review 1 of its pull requests (`_review1_recorded`), for this
    round alone."""
    told: dict[str, str] = field(default_factory=dict)
    """Start ID -> what the hub was told the start waits for (`_start_blocked`); told once more after a restart."""
    bearers: dict[tuple[str, int], tuple[str, dict[str, str | None]]] = field(default_factory=dict)
    """`(repository key, number)` -> `(head sha, {order: workgroup})`: for each order of the head - a check's name,
    `ALL_LIGHT` - the workgroup its newest start named (`StartIntent.wg`; None for one that named none),
    the newest order last. Compared again before each ordered check starts (`_bearer_changed`), for that check alone: a
    start another workgroup gives for one check releases nothing the first one ordered. Kept in the ledger, dropped with
    the head."""
    unserved: set[str] = field(default_factory=set)
    """The listed starts this controller reported as `NOT_SERVED` (`_unserved`); asked once more after a restart."""
    orphans: list[Orphan] = field(default_factory=list)
    """Heads with open checks an earlier start followed (`LEDGER`) that this start has neither ended (`_settle`) nor
    handed to their head (`_adopt`) yet."""
    cancels: dict[str, str] = field(default_factory=dict)
    """Check ID -> reason: cancels the runner has not taken yet, sent again every tick (`_send_cancels`)."""
    advanced_at: float | None = None
    """When the last tick began (`advance`); a long poll ticks between its heads (`_between`)."""
    gated: dict[tuple[str, int, str], None] = field(default_factory=dict)
    """`(repository key, number, head sha)` whose gate of GitHub Actions was started or found started (`_gate`, at most
    `ORDERS_SEEN_MAX`, oldest out first); kept in the ledger, so a restart starts none again."""
    gate_read_at: dict[tuple[str, int, str], float] = field(default_factory=dict)
    """When `_gate` last read GitHub for a head without a Review 1 comment found (its clock); only the current heads of
    open pull requests are kept (`_prune_gate_reads`)."""
    light_config: dict[str, tuple[float, tuple[str, ...] | None]] = field(default_factory=dict)
    """Repository key -> when `_light_of` read its trusted `lifecycle.light_workflows` (its clock) and the answer;
    read again after `poll_seconds`."""
    ledger_loaded: bool = False
    ledger_text: str | None = None
    """The ledger as last written (`_save_ledger` writes only a change); None before the first write and after one that
    failed."""
    schedule: Mapping[str, Any] | None = None
    """The hub's retry schedule of checks as the runner handed it on this tick (`_ask_retry`, `area.schedule_of`):
    `attempts`, `backoff_s`, `reasons`; None - an older hub or runner, or a runner that did not answer - repeats
    nothing (`_again`)."""
    ended_runs: dict[EndedKey, Ended] = field(default_factory=dict)
    """Ended runs of an earlier start whose key a restart must know: the attempt (`Run.attempt`) and the end state, from
    the ledger (`ended`), taken up by `_new_run` (Review 1 round 3 of #1061)."""
    unjudged_since: dict[EndedKey, float] = field(default_factory=dict)
    """Since when the waiting retry decision of an ended run of a head not followed waits (the controller's clock,
    `_judge_left`); in memory only, an entry goes with its decision."""
    parties: dict[tuple[str, str], dict[int, set[str]]] = field(default_factory=dict)
    """`(repository key, commit)` -> every pull request that reported on the commit, with the names of the checks it had
    there, whatever became of them (`_vouched`, before the first report); in the ledger as well. Number 0 stands for
    what a ledger from before this record does not say. By it a left retry decision knows whether it is alone (`_sole`).
    Kept while the commit is the head of an open pull request or the ledger holds something of it (`_prune_ended`)."""
    written: set[tuple[str, str, int, str]] = field(default_factory=set)
    """What the ledger on the disk surely names of `parties` (`_named`): that of the last write or of the file read,
    less what a write that failed since did not name any more, since the disk may hold that one."""
    marked: set[tuple[str, str, int]] = field(default_factory=set)
    """The pull requests of `_marks` a ledger on the disk may name: those of the last write or of the file read, and of
    every write that failed since. A restart may read one, so a report beside them waits for the ledger (`_vouched`)."""
    unproven: set[str] = field(default_factory=set)
    """The repositories whose first list of open pull requests after a ledger without `parties` is still due
    (`_mark_unproven`); in the ledger as well."""
    left_ends: set[EndedKey] = field(default_factory=set)
    """The waiting retry decisions of the ledger only starts of ADR-4463 asked for (`_is_left`), as it was read, and in
    the ledger again while they wait: the marks (`poll_only`) go with the head, and `_end_waiting` ends such a decision
    after that. The difference to develop for a head replaced by a newer one: there "superseded by a newer head" goes
    out for each of them, here only on a name nobody else has anything for on the commit (`_alone`)."""
    left_runs: dict[EndedKey, tuple[int, str, float]] = field(default_factory=dict)
    """The runs of a head or definition the controller left (`_leave_run`): the last attempt, its end state and when it
    was left (wall clock); a run still open then counts as `error`. When the head or definition comes back, a check goes
    on under the key of its last run, and a new order of one that did not pass starts under a key none of them used, so
    it never joins an older end the runner keeps. Kept for `LEFT_KEEP_S`, also in the ledger (`left`)."""
    schedule_known: bool = False
    """The runner answered `retry` on this tick with a schedule or a definite none; False while it answers `not_ready`
    (no device state since its start) or is away: the retry decision of an `error` end then waits (`Run.awaiting`)."""
    org_name: OrgName | None = None
    """The organization behind the address of `task_url` with its current unique name, as the runner's last answer of
    `retry` named it (`_ask_retry`), kept while the runner does not answer; None: the links stay as configured."""
    org_asked: bool = False
    """The runner answered for `org_name` since this start; until then a poll asks before its first links (`poll`)."""
    answer_s: float = RUNNER_ANSWER_S
    """How long one call of the runner may take (`_call`, `RUNNER_ANSWER_S`)."""
    slow_answer_s: float = RUNNER_SLOW_ANSWER_S
    """How long one call of `SLOW_OPS` may take (`_call`, `RUNNER_SLOW_ANSWER_S`)."""
    unsent: list[tuple[str, str, str, str, dict[str, Any]]] = field(default_factory=list)
    """Audit rows the runner did not take (`_audit_row`): `(task, target, place, result, detail)`, sent again on every
    tick until it takes them (`_send_audits`), at most `AUDIT_UNSENT_MAX`; in memory only (a restart starts with new
    audit targets, `audit_key`)."""

    def __post_init__(self) -> None:
        if self.metrics.started_at is None:
            self.metrics.started_at = self.clock()

    @property
    def pulls(self) -> Pulls:
        """The pull requests sessions of the platform created, asked through the runner within `slow_answer_s`."""
        return RunnerPulls(BoundedLink(self), self.config)

    async def _call(self, op: str, **body: Any) -> dict[str, Any]:
        """One call of the runner over the link, answered within `answer_s` (`slow_answer_s` for `SLOW_OPS`), else
        `LinkTimeout`: the controller works on and asks again on a later tick, so one runner operation that hangs never
        stalls the loop. A call the runner does not answer (`LinkDown`, also `LinkTimeout`) is counted by its op
        (`agent_ci_link_failures_total`). A `pull` of `_ask_missed` waits `answer_s`: it holds a tick, and the runner
        keeps a later answer that names an owner for the next question (`ci.beside`)."""
        slow = op in SLOW_OPS and not (op == "pull" and self.asking_missed)
        wait = self.slow_answer_s if slow else self.answer_s
        try:
            return await asyncio.wait_for(self.link.call(op, **body), wait)
        except TimeoutError:
            self.metrics.link[op] += 1
            self.log(f"ci.link_timeout op={op} wait_s={wait:g}")
            raise LinkTimeout(op) from None
        except LinkDown:
            self.metrics.link[op] += 1
            raise

    async def mirrored(
        self, repo: str, sha: str, age: int, creations: list[dict[str, Any]], refused: dict[str, str] | None
    ) -> dict[str, Any] | None:
        """What the hub holds of the controller's own reports on a commit and decides on its creations without an answer
        and on the report GitHub refused as a check run (op `reports`, `ci.reports`); None while the runner
        or the hub does not say: `AppGitHub` then waits, as it does for an answer without a decision, which is all an
        older one gives."""
        try:
            return await self._call("reports", repo=repo, sha=sha, age=age, creations=creations, refused=refused)
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.reports_unknown error={getattr(error, 'code', type(error).__name__)}")
            return None

    # -- audit -----------------------------------------------------------------------------------------------------

    async def _audit(
        self,
        task_id: str,
        head: tuple[Repository, int, str],
        stage: str,
        *,
        check: str | None = None,
        result: str = "ok",
        reason: str | None = None,
        state: str | None = None,
        cpus: int | None = None,
        duration_ms: int | None = None,
        workvm_id: str | None = None,
        job_id: str | None = None,
        check_id: str | None = None,
        basis: str = "pull_request",
    ) -> bool:
        repository, number, sha = head
        target = target_of(self.audit_key, repository.key, number, sha, check)
        detail: dict[str, Any] = {
            "stage": stage,
            "event": EVENT,
            "basis": None if stage == "refused" else basis,
            "reason": reason,
            "result": state,
            "cpus": cpus,
            "duration_ms": duration_ms,
            "workvm_id": workvm_id,
        }
        if job_id is not None:  # JOB-TIMELINE: only an area that names the job takes the key; an older one refuses it
            detail["job_id"] = job_id
        if check_id is not None:  # the row's log reference: the check's `ci.check` event (ADR-080, 2026-12-16)
            detail["check_id"] = check_id
        return await self._audit_row(task_id, target, f"number={number}", result, detail)

    async def _audit_row(self, task_id: str, target: str, place: str, result: str, detail: Mapping[str, Any]) -> bool:
        """One audit row `ci.job` through the runner; `place` names it in the controller's own log line (a pull
        request's number). A row the runner does not take because it is away or does not answer in time (`LinkDown`)
        is kept in `unsent` and sent again on every tick until it takes it (`_send_audits`), so no `accepted` or
        `ended` row is lost while the runner is away; each call that timed out may have been taken, so the hub may
        get such a row once per call that timed out. A row the runner refuses (`LinkRefused`) is refused for good
        and only logged, as before."""
        stage = detail["stage"]
        try:
            await self._call("audit", task_id=task_id, target_id=target, result=result, detail=dict(detail))
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.audit_failed {place} target={target} stage={stage} error={type(error).__name__}")
            if isinstance(error, LinkRefused):
                return False
            self.unsent.append((task_id, target, place, result, dict(detail)))
            if len(self.unsent) > AUDIT_UNSENT_MAX:
                dropped = self.unsent.pop(0)
                self.log(f"ci.audit_dropped {dropped[2]} target={dropped[1]} stage={dropped[4]['stage']}")
            return False
        self.log(f"ci.audit {place} target={target} stage={stage}")
        return True

    async def _send_audits(self) -> None:
        """Send the audit rows the runner did not take again (`unsent`), oldest first, until one finds the runner away
        or without an answer: the rest waits for the next tick. A row the runner refuses now is refused for good (logged
        and dropped)."""
        while self.unsent:
            task_id, target, place, result, detail = self.unsent[0]
            try:
                await self._call("audit", task_id=task_id, target_id=target, result=result, detail=detail)
            except LinkDown:
                return
            except LinkRefused as refused:
                self.unsent.pop(0)
                self.log(f"ci.audit_failed {place} target={target} stage={detail['stage']} error={refused.code}")
                continue
            self.unsent.pop(0)
            self.log(f"ci.audit {place} target={target} stage={detail['stage']} again=1")

    # -- polling ---------------------------------------------------------------------------------------------------

    async def poll(self) -> None:
        """Module docstring steps 1-6 for every repository, and the heads of the ledger (`_settle`). Outdated heads go
        first: the open pull requests of every repository are read and every head that is closed or superseded - and
        every orphan that is - releases its checks before any new head is accepted, so the slow acceptance of many
        heads (after a restart every head is new) never holds up a release. While the poll takes longer than a tick,
        the ticks go on between its heads (`_between`)."""
        self._load_ledger()
        used = {(head.repository.key, head.sha, run.check.context) for head in self.heads.values() for run in head.runs}
        used |= {item.place for item in self.leftovers}
        self.settled = {place: failed for place, failed in self.settled.items() if place in used}
        self.fallen = {place: orders for place, orders in self.fallen.items() if place in used}
        if self.advanced_at is None:
            self.advanced_at = self.clock()  # the first poll of a start, the longest, ticks after `TICK_S` as well
        self.began = self.clock() if self.began is None else self.began
        if self.config.org_segment is not None and not self.org_asked:
            await self._ask_retry()  # the first poll posts links before the first tick: with the current name as well
        complete = True
        listed: list[tuple[Repository, list[Pull]]] = []
        starts = await self._read_starts()
        await self._unserved(starts or [])
        for repository in self.config.repositories:
            try:
                pulls = await self.github.open_pulls(repository)
            except GitHubUnavailable as error:
                self.metrics.github["open_pulls"] += 1
                self.log(f"ci.github_failed call=open_pulls error={error.kind}")
                complete = False
                continue
            listed.append((repository, pulls))
            for key in [key for key in self.missed if key[0] == repository.key]:
                del self.missed[key]  # this poll asks for the heads it listed; an older head never comes back
            self._note_heads(repository, pulls)
            self._mark_unproven(repository, pulls)
            self._revoke_left(repository, pulls)  # first: whatever follows finds no release of a head that left
            await self._close_gone(repository, {pull.number for pull in pulls})
            await self._orders(repository, pulls)
            await self._starts(repository, pulls, starts)
            for pull in pulls:
                await self._supersede(repository, pull)
            await self._settle(repository, pulls)
        for repository, pulls in listed:
            for pull in pulls:
                await self._pull(repository, pull)
                self._note_unfollowed(repository, pull)
                await self._gate(repository, pull)
                await self._between()
            await self._settle(repository, pulls)
            self._prune_ended(repository, pulls)
            self._prune_gate_reads(repository, pulls)
            if self.migrations is not None:
                await self.migrations.poll(repository, pulls)
            await self._tidy_runs(repository, pulls)
            await self._releases(repository, pulls)
        if complete:
            self.metrics.polled_at = self.clock()
        self.sweep_spool()
        self._save_ledger()

    async def _gate(self, repository: Repository, pull: Pull) -> None:
        """Step 1b of the module docstring (ADR-1145): the gate of the light checks of GitHub Actions for a pull request
        whose light checks may start (`light_allowed`: no draft, or a draft that carries the label `ci`) and whose
        current head has the defect-free Review 1 comment the A38 guard counts (`first_review`), once per pull request
        and head (`gated`, kept in the ledger). It is not started when each light workflow has a run on the head already
        (`gate_started`: the gate dispatched them), and only when the comment's own gate cannot have started them
        (`gate_due`: the label `ci` came after the Review 1 comment and no dispatched run of the gate since it is
        still queued or running, or the gate's own run of that comment ended without dispatching every light workflow) -
        never in the window between the comment, or the platform's own start after the label, and the dispatch of its
        gate. Whether the head is reviewed now is `_review1`, the one rule a queued check asks as well, with the
        runner's fresh answer of `review` alone naming the rule: the comment rule (GitHub read at most once per
        `poll_seconds` per head, a counted comment kept) or the hub's record, and with a clean record the gate starts
        nothing: the hub dispatches the light workflows of the record (`ci_dispatch`), or, in a repository whose light
        checks the platform runs itself (the hub's `light.PLATFORM`), none, and the record releases this controller's
        own held checks (`_advance`). A followed head with a held
        check is the tick's to read in the same round (poll, then advance), as before; every other head is read here,
        also an unreviewed one whose checks all started, and one whose held checks only starts of ADR-4463 queued, for
        which no tick reads GitHub (`_for_poll_only`). So a followed head whose gate was started before a restart is
        read here once more, whether or not such a start waits: this start of the controller does not know its Review 1
        yet. Where a start of ADR-4463 left no check held, the Review 1 is counted here instead of by the tick; the gate
        then begins with the next poll, as it does without the start, so the start causes no read of GitHub."""
        key = (repository.key, pull.number, pull.head_sha)
        if not light_allowed(pull):  # the label compared as the gate compares it
            return
        if release_attribution(repository, pull.number, pull.head_ref, pull.base_ref, pull.same_repository) is not None:
            return  # a release pull request keeps its light checks without Review 1 and without the gate (ADR-957)
        followed = self.heads.get((repository.key, pull.number))
        head = followed if followed is not None and followed.sha == pull.head_sha else None
        if key in self.gated and (head is None or not head.checks or head.reviewed_by is not None):
            return
        # the tick reads the Review 1 of a head with a held check itself (`_review1`), as before
        ticks = head is not None and any(head.held(run) and not self._for_poll_only(head, run) for run in head.runs)
        now = self.clock()
        read_at = self.gate_read_at.get(key)
        if ticks or (read_at is not None and now - read_at < self.config.poll_seconds):
            return
        self.gate_read_at[key] = now
        marks = self.poll_only.get((repository.key, pull.number))
        early = head is not None and not head.reviewed and marks is not None and marks.sha == head.sha
        source, _wait = await self._review1(repository, pull.number, pull.head_sha, head=head)
        if source in (None, BY_RECORD) or key in self.gated:
            return  # held (`_review1` named why), or the clean record starts the light checks (docstring above)
        if early:
            del self.gate_read_at[key]  # the next poll goes on
        outcome = None if early else await self._gate_outcome(repository, pull, source != BY_GITHUB)
        if outcome is None:
            return
        self.gated[key] = None
        self.gate_read_at.pop(key, None)
        while len(self.gated) > ORDERS_SEEN_MAX:
            del self.gated[next(iter(self.gated))]
        self.log(f"ci.gate number={pull.number} sha={pull.head_sha[:12]} outcome={outcome}")

    async def _gate_outcome(self, repository: Repository, pull: Pull, known: bool) -> str | None:
        """The reads and the start of `_gate` at GitHub: `ran` (each light workflow has a run on the head), `dispatched`
        or `absent` (`dispatch_gate`); None when nothing is to be started now - no Review 1 comment of the head (read
        here for a head the controller does not follow), the comment's gate may still dispatch (`gate_due`), or GitHub
        did not answer (logged). A repository whose trusted `.github/pr-guard.json` names `lifecycle.light_workflows`
        gets them dispatched by the controller itself instead (`_light`, step 1c of the module docstring); a failed read
        of that file starts nothing, never the gate."""
        try:
            workflows = await self._light_of(repository)
            if workflows is not None:
                return await self._light(repository, pull, workflows)
            if not known and not await self.github.first_review(repository, pull.number, pull.head_sha):
                return None
            if await self.github.gate_started(repository, pull.head_sha):
                return "ran"
            if not await self.github.gate_due(repository, pull.number, pull.head_sha, pull.draft):
                return None  # asked again on a later poll
            return await self.github.dispatch_gate(repository, pull.number, pull.base_ref)
        except GitHubUnavailable as error:
            self.metrics.github["gate"] += 1
            self.log(f"ci.github_failed call=gate error={error.kind}")
            return None

    async def _light_of(self, repository: Repository) -> tuple[str, ...] | None:
        """The light workflows the repository's trusted `.github/pr-guard.json` names (`AppGitHub.light_workflows`),
        read at most once per `poll_seconds` per repository; None: the repository keeps the gate. A failed read raises
        (`GitHubUnavailable`), so nothing is started for that poll."""
        now = self.clock()
        kept = self.light_config.get(repository.key)
        if kept is not None and now - kept[0] < self.config.poll_seconds:
            return kept[1]
        found = await self.github.light_workflows(repository)
        self.light_config[repository.key] = (now, found)
        return found

    async def _light(self, repository: Repository, pull: Pull, workflows: tuple[str, ...]) -> str | None:
        """Step 1c of the module docstring (`light`): the light workflows of a repository without the gate, dispatched
        by the controller after the defect-free Review 1 comment of the current head. None when nothing is to be done
        now - the pull request is a fork's, targets another base than `develop` or comes from a long-lived branch
        (`light.refusal`; checked again on every poll, nothing read at GitHub), or no Review 1 comment of the head is
        found (`first_review_at`, read also for a head the controller follows, since its time is needed). Else, per
        workflow in the configured order: `ran` when it has a run on the head created since that comment (a replay after
        a restart or after a failed later dispatch starts nothing twice; a run created before it - an earlier head's
        dispatch that landed on this commit after a push and failed its head check - does not count), `skipped` when its
        file at the head declares no input `head` (or none at all), else the answer of the dispatch with exactly the
        inputs the file declares among `pr`, `head` and `base`. Right before each dispatch the pull request's head is
        read again (`head_of`): when it moved, nothing more is started and nothing is marked (`ci.light_moved`), and
        the new head is judged on a later poll. The outcome names each, `light <workflow>=<outcome> ...`."""
        reason = light.refusal(same_repository=pull.same_repository, base_ref=pull.base_ref, head_ref=pull.head_ref)
        if reason is not None or pull.head_ref is None:
            return None
        reviewed_at = await self.github.first_review_at(repository, pull.number, pull.head_sha)
        if reviewed_at is None:
            return None
        outcomes: list[str] = []
        for workflow in workflows:
            if await self.github.light_started(repository, workflow, pull.head_sha, reviewed_at):
                outcomes.append(f"{workflow}=ran")
                continue
            declared = await self.github.workflow_inputs(repository, workflow, pull.head_sha)
            if declared is None or light.REQUIRED_INPUT not in declared:
                outcomes.append(f"{workflow}=skipped")
                continue
            if await self.github.head_of(repository, pull.number) != pull.head_sha:
                self.log(f"ci.light_moved number={pull.number} sha={pull.head_sha[:12]}")
                return None
            inputs = light.inputs_for(declared, number=pull.number, head=pull.head_sha, base=pull.base_ref)
            answer = await self.github.dispatch_light(repository, workflow, pull.head_ref, inputs)
            outcomes.append(f"{workflow}={answer}")
        return " ".join(["light", *outcomes])

    async def _supersede(self, repository: Repository, pull: Pull) -> None:
        """End the head the controller follows for `pull` when the pull request has a newer head (`superseded`)."""
        key = (repository.key, pull.number)
        head = self.heads.get(key)
        if head is not None and head.sha != pull.head_sha:
            await self._end_head(head, "superseded", NEWER_HEAD)
            del self.heads[key]

    async def _between(self) -> None:
        """A tick (`advance`) between two heads of a poll once `TICK_S` passed since the last one (or since the first
        poll of this start began): a poll that accepts many heads (after a restart every head is new) must not hold up
        the start, the follow-up and the cancels of the checks."""
        if self.advanced_at is not None and self.clock() - self.advanced_at >= TICK_S:
            await self.advance()

    # -- the ledger (module docstring, "The ledger") ----------------------------------------------------------------

    @property
    def ledger(self) -> Path:
        return self.config.spool / LEDGER

    def _load_ledger(self) -> None:
        """Read the ledger once, at the first poll or tick of this start: its heads become `orphans`, its cancels are
        sent again. A missing ledger is an empty one; one that does not fit is logged and left out (and overwritten)."""
        if self.ledger_loaded:
            return
        self.ledger_loaded = True
        try:
            data = json.loads(self.ledger.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            self.log("ci.ledger_invalid")
            self._load_parties(None)
            return
        if not isinstance(data, dict):
            data = {}
        heads, cancels = data.get("heads"), data.get("cancels")
        orders, pending = data.get("orders", []), data.get("pending", [])  # absent in a ledger of an older start
        if (
            not isinstance(heads, list)
            or not isinstance(cancels, dict)
            or not isinstance(orders, list)
            or not isinstance(pending, list)
        ):
            self.log("ci.ledger_invalid")
            self._load_parties(None)
            return
        self._load_commands(orders, pending)
        self.gated.update(dict.fromkeys(self._heads_of(data.get("gated", []))))
        self._load_releases(data.get("past_review", []))
        self._load_opened(data.get("opened", []))
        self._load_bearers(data.get("bearers", []))
        self._load_marks(data.get("poll_only", []))
        self._load_starts(data.get("starts", []))
        self._load_ended(data.get("ended", []))
        left = data.get("left_ends", [])  # absent while none waits, and in a ledger of an older start
        left = left if isinstance(left, list) else []
        self.left_ends = {
            key
            for key, ended in self.ended_runs.items()
            if ended[6] is not None and (self._is_left(key) or [*key] in left)
        }
        self._load_left(data.get("left", []))
        if "orders" not in data:
            # a ledger of a start before #895 knows no handled command: the first successful and complete read of each
            # repository marks the commands it returns handled without applying them, so the deploy replays none
            # (`_orders`, `_reconcile`)
            self.seeding = {repository.key for repository in self.config.repositories}
        else:
            # repositories whose first successful and complete read was still due when the last start stopped (Review 2
            # of #900): they still seed, also after further restarts, until such a read
            seeding = data.get("seeding", [])
            self.seeding = {
                str(key).lower()
                for key in (seeding if isinstance(seeding, list) else [])
                if isinstance(key, str) and self.config.repository(key) is not None
            }
        found = [orphan_of(entry) for entry in heads]
        self.orphans = [orphan for orphan in found if orphan is not None and self.config.repository(orphan.repo)]
        self.cancels.update(
            {
                check_id: reason
                for check_id, reason in cancels.items()
                if CHECK_ID.fullmatch(check_id) is not None and isinstance(reason, str) and reason in CANCEL_REASONS
            }
        )
        unproven = data.get("unproven", [])
        self.unproven = {key for key in (unproven if isinstance(unproven, list) else []) if isinstance(key, str)}
        self._load_parties(data.get("parties"))
        self.written, self.marked = self._named(), self._marks()
        dropped = len(heads) - len(self.orphans)
        self.log(f"ci.ledger_loaded heads={len(self.orphans)} cancels={len(self.cancels)} dropped={dropped}")

    def _load_parties(self, entries: object) -> None:
        """Who reported on which commit (`parties`). A ledger of an older start has none, and one that does not fit
        proves nothing: every commit the ledger names something of then counts as one others may have reported on, and
        so does every head of an open pull request of the next list (`unproven`, `_mark_unproven`)."""
        found = [parties_of(entry) for entry in entries] if isinstance(entries, list) else [None]
        known = [entry for entry in found if entry is not None]
        self.parties.update({key: numbers for key, numbers in known if self.config.repository(key[0]) is not None})
        if len(known) == len(found):
            return
        self.unproven = {repository.key for repository in self.config.repositories}
        named = {(key[0], key[2]) for key in self.ended_runs}
        named |= {(orphan.repo.lower(), orphan.sha) for orphan in self.orphans}
        for place in named:
            self.parties.setdefault(place, {})[0] = set()

    def _mark_unproven(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """The first list of the open pull requests after a ledger that does not say who reported where (`unproven`):
        a pull request may have passed before that start and be followed no more, so each of these heads counts as one
        others may have reported on, for as long as it is in `parties`. A commit that comes later is told apart."""
        if repository.key in self.unproven:
            self.unproven.discard(repository.key)
            for pull in pulls:
                self.parties.setdefault((repository.key, pull.head_sha), {})[0] = set()

    @staticmethod
    def _heads_of(entries: object) -> list[tuple[str, int, str]]:
        """The heads of the ledger's `gated` (`_gate`, ADR-1145); an entry that does not fit is left out."""
        found: list[tuple[str, int, str]] = []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, list) or len(entry) != 3:
                continue
            repo, number, sha = entry
            if (
                isinstance(repo, str)
                and isinstance(number, int)
                and not isinstance(number, bool)
                and isinstance(sha, str)
                and SHA_RE.fullmatch(sha) is not None
            ):
                found.append((repo, number, sha))
        return found

    def _load_bearers(self, entries: object) -> None:
        """The workgroups the checks of the heads were started for (`bearers`); an entry that does not fit, or names a
        repository no longer served, is left out."""
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, list) or len(entry) != 4 or not isinstance(entry[3], list):
                continue
            repo, number, sha, orders = entry
            if not all(isinstance(order, list) and len(order) == 2 for order in orders):
                continue
            orders = [order for order in orders if _without_heavy(order[:1])]
            found = command_of({"repo": repo, "number": number, "sha": sha, "names": [name for name, _wg in orders]})
            if found is None or self.config.repository(found[0]) is None:
                continue
            if all(wg is None or (isinstance(wg, str) and START_ID.fullmatch(wg)) for _name, wg in orders):
                self.bearers[found[:2]] = (found[2], dict(orders))

    def _load_releases(self, entries: object) -> None:
        """What admins' starts released of the heads (`past_review`): only what was spent goes on, asked for with
        `joined`; what still waited is over (`Exemption`), and its checks say so (`cut`). An entry that does not fit is
        left out."""
        for entry in entries if isinstance(entries, list) else []:
            found = exemption_of(entry)
            if found is None:
                continue
            key, release, waited = found
            if release.sent:
                self.past_review[key] = release
            if waited:
                self._cut_off(key, release.sha, waited)
                self.log(f"ci.release_dropped number={key[1]} checks={len(waited)} reason=restart")

    def _load_opened(self, entries: object) -> None:
        """The release pull requests an earlier start opened that the hub does not keep yet (`opened`); an entry that
        does not fit, or names a rule no longer served, is left out."""
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, list) or len(entry) != 4 or not all(isinstance(part, str) for part in entry[:3]):
                continue
            key, head, base, number = entry
            repository = self.config.repository(key)
            if repository is not None and (head, base) in repository.releases and type(number) is int and number >= 0:
                self.opened[repository.key, head, base] = number

    def _opened_entry(self) -> dict[str, Any]:
        """What the ledger keeps of `opened`; nothing while it is empty, as in a ledger of an older start."""
        rows = [[*rule, number] for rule, number in sorted(self.opened.items())]
        return {"opened": rows} if rows else {}

    def _load_marks(self, entries: object) -> None:
        """What only starts of ADR-4463 asked for (`poll_only`), after the pending orders and `bearers`. An entry
        without the word `scoped` is of a controller from before the hub's word `outside`: it took an admin's start
        outside the core repositories without its workgroup, so nothing says for whom such an order waits. An order of
        it that names no workgroup (`bearers`) is dropped, from the pending orders as well, and starts nothing: the hub
        holds its start as taken, and a new start orders the check again."""
        for entry in entries if isinstance(entries, list) else []:
            found = poll_only_of(entry)
            if found is None or not isinstance(entry, dict):
                continue
            key, kept = found
            if entry.get("scoped") is not True:
                sha, named = self.bearers.get(key, ("", {}))
                proven = {name for name in kept.orders if sha == kept.sha and named.get(name.removeprefix(AGAIN))}
                unproven = {name for name in kept.orders - proven if not name.startswith(SERVED)}
                waits, names = self.pending.get(key, ("", set[str]()))
                if unproven and waits == kept.sha:
                    left = names - unproven
                    if any(not name.startswith(SERVED) for name in left):
                        self.pending[key] = (waits, left)
                    else:
                        del self.pending[key]
                if unproven:
                    kept.orders -= unproven
                    self._bear_nobody(key, kept.sha, unproven)
                    self.log(f"ci.order_unproven number={key[1]} checks={len(unproven)}")
            self.poll_only[key] = kept

    def _bear_nobody(self, key: tuple[str, int], sha: str, names: set[str]) -> None:
        """The checks of orders the ledger of an older controller kept without a workgroup (`_load_marks`) are borne by
        nobody (`NOBODY`): one that controller had queued already comes back with its head (`_resume`) and would start
        for whichever workgroup bears the run now. It waits like a check ordered for another workgroup
        (`_borne_by_another`) until a new order of it names who asks (`_bear`); a running check is left alone. The
        ledger keeps it with `bearers`. A name `bearers` does not hold was ordered before every entry it keeps, so it
        stands first, and a later order of every light check without a workgroup still lifts it (`_bearer_changed`).
        Where `bearers` held another check already, the older controller wrote the unscoped one as None: an order
        without a workgroup that lifts takes the name out of `PollOnly.orders`, so a None of a name still there is of
        the unscoped start and becomes `NOBODY` in its place. That holds for the name as it stands only: an ordinary
        start of the check leaves the mark of an unscoped order to run it again (`AGAIN`) in `PollOnly.orders`
        (`_mark_orders`), so beside that mark alone a None may be the later order that lifts, and it stays. The entry
        of another head is left alone."""
        known, named = self.bearers.get(key, (sha, {}))
        if known != sha:
            return
        orders = {name.removeprefix(AGAIN) for name in names}
        # among themselves the markers need no place: each names nobody, whichever of them is read as the newer
        placed: dict[str, str | None] = {order: NOBODY for order in orders if order not in named}
        for order, wg in named.items():
            placed[order] = NOBODY if wg is None and order in names else wg
        self.bearers[key] = (sha, placed)

    def _load_starts(self, starts: object) -> None:
        """The hub's starts whose end the hub had not confirmed when the last start stopped (`_starts`): their end is
        asked again, except a refusal of a start of unknown origin (`start_intent_of`), and an admin's past the review
        rule is ended for good (`StartIntent`), which the checks it ordered say (`cut`): the hub may hold it as taken
        and nothing ran. An entry that does not fit, or names a repository no longer served, is left out."""
        for entry in starts if isinstance(starts, list) else []:
            found = start_intent_of(entry)
            if found is not None and self.config.repository(found[1].repo) is not None:
                ident, intent = found
                if intent.past:
                    intent.since = self.clock()  # remembered from now on: no clock says how long the stop took
                    self._cut_off((intent.repo, intent.number), intent.sha, set(intent.names))
                self._keep(ident, intent)

    def _cut_off(self, key: tuple[str, int], sha: str, names: set[str]) -> None:
        """The controller's stop ended what an admin's start ordered of these checks (`cut`)."""
        known, before = self.cut.get(key, ("", set[str]()))
        self.cut[key] = (sha, names | before if known == sha else names)

    def _keep(self, ident: str, intent: StartIntent) -> None:
        """Remember the start (`start_intents`). Past `ORDERS_SEEN_MAX` the oldest goes, but never an admin's past the
        review rule, whose revocation would be forgotten with it; where only such ones are left the new one is not
        taken up, and the hub lists it again on the next poll."""
        if ident not in self.start_intents and len(self.start_intents) >= ORDERS_SEEN_MAX:
            oldest = next((known for known, kept in self.start_intents.items() if not kept.past), None)
            if oldest is None:
                return
            del self.start_intents[oldest]
        self.start_intents[ident] = intent

    def _load_commands(self, orders: list[Any], pending: list[Any]) -> None:
        """The manual commands of the ledger (module docstring, step 2a): a handled one is never applied again, a
        pending one waits for its head again. An entry that does not fit, or names a repository no longer served, is
        left out."""
        for entry in orders:
            found = command_of(entry)
            ident = entry.get("id") if isinstance(entry, dict) else None
            if (
                found is not None
                and isinstance(ident, int)
                and not isinstance(ident, bool)
                and self.config.repository(found[0]) is not None
            ):
                self.handled[ident] = found
                self.seen[ident] = None
        for entry in pending:
            found = command_of({**entry, "names": _without_heavy(entry.get("names"))} if type(entry) is dict else entry)
            if found is not None and found[3] and self.config.repository(found[0]) is not None:
                repo, number, sha, names = found
                self.pending[(repo, number)] = (sha, set(names))

    def _entry(self, head: Head) -> dict[str, Any]:
        """The ledger's entry of a followed head: its open checks only - a check that ended keeps its final status."""
        runs = [run for run in head.runs if run.state not in FINAL]
        return Orphan(
            head.repository.repo,
            head.number,
            head.sha,
            head.version,
            tuple((run.check.name, run.check_id) for run in runs),
            self.target(head),
            tuple(run.check.name for run in runs if head.says(run)),
            tuple(run.check.name for run in runs if run.ordered),
            tuple((run.check.name, run.attempt) for run in runs if run.attempt),
            head.queued_at,
            tuple((run.check.name, run.tries) for run in runs if run.tries),
            tuple(
                (run.check.name, run.not_before_wall)
                for run in runs
                if run.not_before_wall is not None and run.state == "queued"
            ),
            tuple(
                (run.check.name, run.again[0], run.again[1])
                for run in runs
                if run.again is not None and run.state == "queued"
            ),
            tuple(run.check.name for run in runs if run.unsure and run.state == "queued"),
            head.sums,
            tuple(run.check.name for run in runs if run.own and not head.repository.per_check),
        ).entry()

    def _ended_entries(self) -> list[dict[str, Any]]:
        """The ended runs whose key and end a restart must know (`ended_runs`): of every followed head each run that
        ended under a later key than the first (`Run.attempt`), has the status `error`, or is of an ordered check (a
        new command after a restart takes the next key, so it never joins the old end), and the entries of an earlier
        start no run took up yet (`_new_run`; `_prune_ended` drops those of a closed pull request or an older head).
        Bounded like the heads: at most one entry per check of the definition of each open pull request's current
        head."""
        found: dict[EndedKey, Ended] = dict(self.ended_runs)
        for head in self.heads.values():
            for run in head.runs:
                kept = run.attempt or STATUS_OF.get(run.state) == "error" or run.ordered
                if run.state in FINAL and kept:
                    key = (head.repository.key, head.number, head.sha, head.version, run.check.name)
                    waits = run.awaiting
                    # the final status of the end (`want`), not the one GitHub took last (`posted`): a final post
                    # GitHub refused is still owed, and a restart restores what it owes (Review 2 of #1061)
                    shown = run.want if waits is None else waits.status
                    status = None if shown is None else shown[1]
                    pending = None if waits is None else waits.wall
                    own, whole = self._owes(head, run)
                    ordered = waits is not None and run.ordered
                    found[key] = (
                        run.attempt,
                        run.state,
                        run.tries,
                        run.final,
                        run.reason,
                        status,
                        pending,
                        ordered,
                        own,
                        whole,
                    )
        return [
            {
                "repo": repo,
                "number": number,
                "sha": sha,
                "version": version,
                "name": name,
                "attempt": attempt,
                "state": state,
                # the schedule's count and its judgement go with the key: a restart never gives a fresh budget
                **({"tries": tries} if tries else {}),
                **({"final": True} if final else {}),
                **({"reason": reason} if reason is not None else {}),
                **({"status": status} if status is not None else {}),  # the description the end owes
                # the retry decision still waits for the hub's schedule: a restart judges it, never starts it afresh
                **({"pending": pending} if pending is not None else {}),
                **({"ordered": True} if ordered else {}),  # with `pending`: the run again starts on a draft as well
                **({"own": True} if own else {}),  # with `pending`: its own status waits for a last word
                **({"whole": True} if whole else {}),  # with `pending`: the aggregate waits for one
            }
            for (repo, number, sha, version, name), (
                attempt,
                state,
                tries,
                final,
                reason,
                status,
                pending,
                ordered,
                own,
                whole,
            ) in sorted(found.items(), key=lambda item: item[0])
        ]

    @staticmethod
    def _owes(head: Head, run: Run) -> tuple[bool, bool]:
        """The statuses that wait for the ended run's last word, its own and the aggregate, as the ledger keeps them
        (`Ended`): while its retry decision waits those the head posts, and afterwards the ones the repository's
        `statuses` no longer names, until GitHub took them."""
        if run.awaiting is not None:
            return head.says(run), head.sums
        own = run.own and not head.repository.per_check and run.want != run.posted
        return own, head.whole and not head.repository.aggregated and head.summary() != head.summary_posted

    def _load_ended(self, entries: object) -> None:
        """The ended runs of the ledger (`ended`, absent in a ledger of an older start); an entry that does not fit is
        left out."""
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            repo, number, sha, version, name, attempt, state = (
                entry.get(key) for key in ("repo", "number", "sha", "version", "name", "attempt", "state")
            )
            # `tries` and `final` are absent when 0 and False (and in a ledger of an earlier version); `tries` takes the
            # bounds of `_attempts_of`: a positive count
            tries, final, reason = entry.get("tries"), entry.get("final", False), entry.get("reason")
            status, pending = entry.get("status"), entry.get("pending")
            ordered, own, whole = (entry.get(flag, False) for flag in ("ordered", "own", "whole"))
            waits = pending is None or (
                isinstance(pending, (int, float))
                and not isinstance(pending, bool)
                and math.isfinite(pending)
                and state == "error"
            )
            counted = tries is None or (isinstance(tries, int) and not isinstance(tries, bool) and tries >= 1)
            named = reason is None or (isinstance(reason, str) and SCHEDULE_REASON.fullmatch(reason) is not None)
            described = status is None or (
                isinstance(status, str) and 0 < len(status) <= aggregate.DESCRIPTION_MAX and status.isprintable()
            )
            if (
                counted
                and named
                and described
                and waits
                and all(isinstance(flag, bool) for flag in (final, ordered, own, whole))
                and isinstance(repo, str)
                and self.config.repository(repo) is not None
                and isinstance(number, int)
                and not isinstance(number, bool)
                and number >= 1
                and isinstance(sha, str)
                and SHA.fullmatch(sha) is not None
                and isinstance(version, str)
                and VERSION.fullmatch(version) is not None
                and isinstance(name, str)
                and NAME.fullmatch(name) is not None
                and isinstance(attempt, int)
                and not isinstance(attempt, bool)
                and attempt >= 0
                and state in FINAL
            ):
                count = 0 if tries is None else int(tries)
                ended: Ended = (
                    attempt,
                    str(state),
                    count,
                    final,
                    None if reason is None else str(reason),
                    None if status is None else str(status),
                    None if pending is None else float(pending),
                    ordered,
                    own,
                    whole,
                )
                self.ended_runs[(repo.lower(), number, sha, version, name)] = ended

    def _load_left(self, entries: object) -> None:
        """The runs of heads the controller left (`left_runs`, absent in a ledger of an older start); an entry that does
        not fit is left out."""
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, list) or len(entry) != 8:
                continue
            repo, number, sha, version, name, attempt, state, at = entry
            texts = ((sha, SHA), (version, VERSION), (name, NAME))
            if (
                isinstance(repo, str)
                and self.config.repository(repo) is not None
                and all(type(value) is int and value >= low for value, low in ((number, 1), (attempt, 0)))
                and all(isinstance(value, str) and shape.fullmatch(value) is not None for value, shape in texts)
                and isinstance(state, str)
                and state in FINAL
                and type(at) in (int, float)
                and math.isfinite(at)
            ):
                self.left_runs[(repo.lower(), number, sha, version, name)] = (attempt, state, float(at))

    def _leave_run(self, key: EndedKey, attempt: int, state: str) -> None:
        """Remember a run of a head or definition the controller leaves (`left_runs`); one still open counts as `error`,
        since the runner may have ended it already. A run under a key it knows never began (`_begin_left` forgets the
        entry then), so the end known there stays."""
        known = self.left_runs.get(key)
        if known is None or attempt > known[0]:
            self.left_runs[key] = (attempt, state if state in FINAL else "error", self.wall())

    def _begin_left(self, head: Head, run: Run) -> None:
        """The check starts, so what is known of its earlier run under this key or an older one is out of date."""
        key = (head.repository.key, head.number, head.sha, head.version, run.check.name)
        left = self.left_runs.get(key)
        if left is not None and left[0] <= run.attempt:
            del self.left_runs[key]

    def _renew_key(self, head: Head, run: Run, orders: set[str]) -> None:
        """Give a queued check that `orders` order the next key where its own would join an end the runner may keep: a
        rerun's first key, and the key of a run from before the head or its definition was left (`left_runs`) when the
        order runs such an end again - a rerun whatever it was, a plain start an `error`. A check whose start got no
        answer (`Run.unsure`) keeps its key: the runner may run it, and joins it."""
        if run.state == "queued" and not run.unsure and self._joins_end(head, run, orders):
            self._next_key(head, run)
            self.log(f"ci.check_ordered_again number={head.number} check={run.check.name}")

    def _next_key(self, head: Head, run: Run) -> None:
        """Every new key of a run the head has: a queued one that has not begun (`_renew_key`), one the hub's schedule
        repeats (`_again`), a new order (`_order_again`) and a stopped one (`_pause`). It takes no admin's release along
        (`Exemption`): one that still waited for this key is logged, and the held check's status says so, unless a newer
        start of an admin releases the order that gives the new key."""
        found, name = self._exempt(head), run.check.name
        if found is not None and found.runs.get(name) == run.attempt and name not in found.given:
            run.unreleased = UNRELEASED
            self.log(f"ci.release_dropped number={head.number} check={name} reason=new_key")
        self._drop_release(head, name)
        run.saved = run.outdated = False
        run.attempt = self._next_attempt(head, run)

    def _joins_end(self, head: Head, run: Run, orders: set[str]) -> bool:
        """Whether the runner may keep an end of the check's key that `orders` run again (`_renew_key`)."""
        check, rerun = run.check, runs_again(run.check, orders)
        left = self.left_runs.get((head.repository.key, head.number, head.sha, head.version, check.name))
        if left is None or left[0] < run.attempt:
            return rerun and not run.attempt
        return rerun or STATUS_OF[left[1]] == "error"

    def _next_attempt(self, head: Head, run: Run) -> int:
        """The attempt of the next run of the check: later than its last one, also of one from before the head or its
        definition was left (`left_runs`)."""
        key = (head.repository.key, head.number, head.sha, head.version, run.check.name)
        left = self.left_runs.get(key)
        return max(run.attempt, 0 if left is None else left[0]) + 1

    def _prune_gate_reads(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """Forget when `_gate` last read GitHub for a head of the repository that is no longer the current head of an
        open pull request (closed, or superseded by a newer head), so `gate_read_at` never grows past the open heads
        (Review 2 of #1145)."""
        current = {(repository.key, pull.number, pull.head_sha) for pull in pulls}
        for key in [key for key in self.gate_read_at if key[0] == repository.key and key not in current]:
            del self.gate_read_at[key]

    def _prune_ended(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """Forget the ended runs of an earlier start whose pull request is closed or has another head now. One whose
        retry decision still waited (`pending`) gets the last word `_end_head` gives such a check (Review 1 of #1181):
        for a newer head `error` "superseded by a newer head" on its own status and the aggregate, as the repository's
        `statuses` names them, again on later ticks until GitHub takes it (`leftovers`); for a closed pull request
        none, as `_end_head` posts none for it. A waiting decision of the current head that can never be restored ends
        as `_settle` ends such an orphan (Review 1 round 2 of #1181): one of an earlier definition of a followed head
        with `error` "superseded by a changed definition" (`NEW_DEFINITION`, `_end_waiting`; for a head not followed
        `_waiting_version`), one of a head refused now with `NOT_CHECKED` (`_pull`, at the refusal)."""
        current = {pull.number: pull.head_sha for pull in pulls}
        superseded: dict[tuple[int, str], None] = {}
        for key in [key for key in self.ended_runs if key[0] == repository.key and current.get(key[1]) != key[2]]:
            if self.ended_runs[key][6] is not None and key[1] in current:
                superseded[(key[1], key[2])] = None
            else:
                found = self.ended_runs.pop(key)
                self._leave_run(key, found[0], found[1])
        for number, sha in superseded:
            self._end_waiting(repository, number, sha, NEWER_HEAD, left=True)
        for (repository_key, number), head in list(self.heads.items()):
            if repository_key == repository.key:
                self._end_waiting(repository, number, head.sha, NEW_DEFINITION, keep=head.version)
        self.unjudged_since = {key: since for key, since in self.unjudged_since.items() if key in self.ended_runs}
        held = set(current.values()) | {key[2] for key in self.ended_runs if key[0] == repository.key}
        held |= {orphan.sha for orphan in self.orphans if orphan.repo.lower() == repository.key}
        held |= {head.sha for head in self.heads.values() if head.repository.key == repository.key}
        held |= {item.sha for item in self.leftovers if item.repository.key == repository.key}
        self.parties = {key: known for key, known in self.parties.items() if key[0] != repository.key or key[1] in held}

    def _enter(self, head: Head) -> bool:
        """`_vouched` for all the head reports: whether it may post now. A head `_accept` takes up right now is not in
        `heads` yet; a ledger written here names it as the next one does, so a controller that stops in between loses no
        check, order or end the head took over."""
        names = {run.check.name for run in head.runs}
        if not names and not head.extra:
            return True
        key, orphans = (head.repository.key, head.number), self.orphans
        if key in self.heads:
            return self._vouched(head.repository, head.number, head.sha, names)
        taken = (*key, head.sha, head.version)  # its orphan's checks are the head's already (`_adopt`)
        self.orphans = [item for item in orphans if (item.repo.lower(), item.number, item.sha, item.version) != taken]
        self.heads[key] = head
        try:
            return self._vouched(head.repository, head.number, head.sha, names)
        finally:
            self.orphans = orphans
            del self.heads[key]

    def _vouched(self, repository: Repository, number: int, sha: str, names: set[str]) -> bool:
        """Remember that the pull request reports on the commit, on the statuses of the checks `names` and the aggregate
        (`parties`), and write it into the ledger before the report. Every report passes here: those of a followed head
        (`_enter`), and each last word whenever it is posted (`_flush`). Whether the report may go out now: always, but
        while the ledger takes no write it waits where another pull request has a check of starts of ADR-4463 alone on
        the commit, now or in a ledger the disk may hold (`marked`). A restart would read a ledger that does not name
        this report, and end that check's retry decision over it (`_sole`)."""
        place = (repository.key, sha)
        self.parties.setdefault(place, {}).setdefault(number, set()).update(names)
        if not self.ledger_loaded or all((*place, number, name) in self.written for name in ("", *names)):
            return True
        left = any(mark[:2] == place and mark[2] != number for mark in self.marked | self._marks())
        return self._save_ledger() or not left

    def _named(self) -> set[tuple[str, str, int, str]]:
        """`parties` as single entries: repository key, commit, pull request, check name ("" for the pull request)."""
        return {
            (*place, number, name)
            for place, known in self.parties.items()
            for number, names in known.items()
            for name in ("", *names)
        }

    def _marks(self) -> set[tuple[str, str, int]]:
        """Repository key, commit and pull request of every check only starts of ADR-4463 asked for (`poll_only`), and
        of every such retry decision that waits (`left_ends`), also when its mark went with the head. An entry of
        `poll_only` that names nothing any more - another order took every check out of it (`PollOnly`) - is no mark;
        what the ledger on the disk may still name of it stays in `marked` until a write replaces it."""
        asked = {key: kept for key, kept in self.poll_only.items() if kept.orders or kept.runs or kept.ordered}
        found = {(key[0], kept.sha, key[1]) for key, kept in asked.items()}
        return found | {(key[0], key[2], key[1]) for key in self._left_waiting()}

    def _left_waiting(self) -> list[EndedKey]:
        """Those of `left_ends` whose decision still waits."""
        return sorted(key for key in self.left_ends if key in self.ended_runs and self.ended_runs[key][6] is not None)

    def _is_left(self, place: EndedKey) -> bool:
        """Whether only starts of ADR-4463 asked for the ended run's check on the pull request's head (`PollOnly`)."""
        marks = self.poll_only.get(place[:2])
        return marks is not None and marks.sha == place[2] and place[4] in marks.runs | marks.ordered

    def _withheld(self, place: EndedKey, found: Ended) -> bool:
        """Whether the ended run is a left retry decision that ended without a report (`_post_left`)."""
        return self._is_left(place) and found[6] is None and found[3] and (found[8] or found[9])

    def _gave_up(self, repository: Repository, number: int, sha: str, name: str | None) -> bool:
        """Whether all that pull request `number` has for the check `name` (None: for the aggregate) on the commit is a
        left retry decision that ended without a report there (`_withheld`); one that posted its end there has a result.
        For the aggregate a paused check beside it, never started, is no contribution; any other check the ledger names,
        or does not account for, is one."""
        key = (repository.key, number)
        head = self.heads.get(key)
        if head is not None and head.sha == sha:
            return False
        silent: set[str] = set()
        others: set[str] = set()
        for place, found in self.ended_runs.items():
            if place[:3] == (*key, sha):
                unsaid = found[9] if name is None else found[8]
                (silent if unsaid and self._withheld(place, found) else others).add(place[4])
        paused: set[str] = set()
        for orphan in self.orphans:
            if (orphan.repo.lower(), orphan.number, orphan.sha) == (*key, sha):
                for check, check_id in orphan.checks:
                    waits = name is None and check_id is None and check not in orphan.ordered
                    (paused if waits else others).add(check)
        if name is not None:
            return name in silent - others
        return bool(silent) and not others and self.parties[(repository.key, sha)][number] <= silent | paused

    def _beside(self, repository: Repository, number: int, sha: str, name: str | None) -> bool:
        """Whether the record names another pull request that has anything for the check `name` (None: the aggregate) on
        the commit: a check, a result whatever and whenever it was, a decision or a status it owes. True as well where
        the ledger cannot tell (number 0)."""
        known = self.parties.get((repository.key, sha), {})
        return 0 in known or any(
            other != number and (name is None or name in names) and not self._gave_up(repository, other, sha, name)
            for other, names in known.items()
        )

    def _sole(self, repository: Repository, number: int, sha: str, name: str | None) -> bool:
        """Whether the ledger proves that nobody but pull request `number` has anything for the check `name` (None: the
        aggregate) on the commit, so its own report was the last one there. False where the ledger cannot tell, also for
        a check named like the status of the migrations, which `MigrationGate` posts for every head."""
        known = self.parties.get((repository.key, sha), {})
        if number not in known or (name is not None and name not in known[number]):
            return False
        return f"agent/{name}" != migration_numbers.CONTEXT and not self._beside(repository, number, sha, name)

    def _alone(self, item: Leftover, number: int) -> bool:
        """Whether `item` of pull request `number`, which goes out only where nobody else has anything (`_sole`), may be
        posted. A followed head that has not reported there yet and a `failure` GitHub took last (`settled`) keep it
        back as well. Only asked, nothing changes: an end that stays unsaid leaves every other head as it is, so nothing
        is posted once more for it (unlike `_yields`)."""
        sole = self._sole(item.repository, number, item.sha, check_named(item.context))
        return sole and not self._reporters(item, number) and not self.settled.get(item.place, (0, False))[1]

    @staticmethod
    def _names(repository: Repository, context: str) -> bool:
        """Whether the repository's `statuses` names the context."""
        return repository.aggregated if check_named(context) is None else repository.per_check

    def _may_say(self, head: Head, context: str) -> bool:
        """Whether the head posts on `context`. A status the repository's `statuses` no longer names, which the head
        only goes on with from before a restart (`Run.own`, `Head.whole`), stands as it is while another pull request
        has anything for it on the commit (`_beside`): nobody would post that one's result there again."""
        beside = self._beside(head.repository, head.number, head.sha, check_named(context))
        return self._names(head.repository, context) or not beside

    def _end_waiting(
        self,
        repository: Repository,
        number: int,
        sha: str,
        note: str,
        *,
        keep: str | None = None,
        names: frozenset[str] | None = None,
        left: bool = False,
    ) -> None:
        """Forget the ended runs of an earlier start for this head (except those of the definition `keep`, with `names`
        those of its checks alone), and give each whose retry decision still waited its last word: `error` with `note`,
        stamped with its definition's digest, on its own status and the aggregate, as the repository's `statuses` names
        them, and on those it named when the check ended (kept as `own` and `whole`), as the own status of a heavy check
        of an older controller, again on later ticks until GitHub takes it (`_leave`). Only two of them stay unsaid
        where another pull request has anything for the same name on the commit (`_alone`, asked again with each post):
        with `left`, for a head replaced by a newer one, those of a decision nobody followed the head for (`left_ends`),
        and an aggregate the repository's `statuses` no longer names."""
        ended: dict[str, dict[str, bool]] = {}  # digest -> context -> whether it is posted only where nobody else is
        for key in [
            key
            for key in self.ended_runs
            if key[:3] == (repository.key, number, sha)
            and (key[3] != keep or (names is not None and key[4] not in names))
        ]:
            found = self.ended_runs.pop(key)
            self._leave_run(key, found[0], found[1])
            if found[6] is not None:
                words, unfollowed = ended.setdefault(key[3], {}), left and key in self.left_ends
                if repository.per_check or found[8]:
                    words[f"agent/{key[4]}"] = unfollowed
                if repository.aggregated or found[9]:
                    alone = unfollowed or not repository.aggregated
                    words[aggregate.CONTEXT] = words.get(aggregate.CONTEXT, True) and alone
        for version, words in sorted(ended.items()):
            for context in sorted(words, key=lambda name: (name == aggregate.CONTEXT, name)):
                text, alone = stamped(version, note), words[context]
                item = Leftover(repository, sha, context, "error", text, None, self.clock(), party=number, alone=alone)
                if self._reported(item, number):
                    continue
                if self._alone(item, number) if alone else not self._yields(item, number):
                    self._leave(item)

    async def _judge_left(self, repository: Repository, pull: Pull) -> None:
        """Decide the waiting retry decisions of a head that is not followed for them: only starts of ADR-4463 asked for
        their checks (`PollOnly`), so no read at GitHub is made for them (KONZEPT E-93) and `_judge` never sees them.
        What the ledger holds is enough (Review 2 of #4562: the status stayed `pending` for ever). Once the hub's
        schedule, or its definite absence, is known, or the decision waited `UNJUDGED_KEEP_S` (`_judge`'s rule, counted
        by the monotonic clock from the first look), the check ends with its own error. It is not run again, whatever
        the schedule says: a run needs the head followed. The next start of it runs it under the next key.

        The decision is over only when GitHub took the statuses, or refused them for good: until then the ledger holds
        it as waiting and the next poll posts them again, so a restart in between loses none. Where it ends without a
        report (`_post_left`) the ledger says so with `own` and `whole`, and the decision is over all the same."""
        key = (repository.key, pull.number)
        marks = self.poll_only.get(key)
        if marks is None or marks.sha != pull.head_sha:
            return
        judged: dict[str, dict[str, Ended]] = {}
        for place, found in self.ended_runs.items():
            pending, name = found[6], place[4]
            if place[:3] != (*key, pull.head_sha) or pending is None or name not in marks.runs | marks.ordered:
                continue
            waited = min(max(0.0, self.wall() - pending), UNJUDGED_KEEP_S)
            since = self.unjudged_since.setdefault(place, self.clock() - waited)
            late = found[4] != RUNNER_RESTARTED and self.clock() - since >= UNJUDGED_KEEP_S
            if self.schedule_known or late:
                judged.setdefault(place[3], {})[name] = found
        for version, ended in sorted(judged.items()):
            silent = await self._post_left(repository, pull, version, ended)
            if silent is None:
                continue
            whole = aggregate.CONTEXT in silent
            for name, (attempt, state, tries, _final, reason, status, *_waited) in ended.items():
                place, own = (*key, pull.head_sha, version, name), f"agent/{name}" in silent
                self.ended_runs[place] = (attempt, state, tries, True, reason, status, None, False, own, whole)
                self.unjudged_since.pop(place, None)
                self.log(f"ci.check_unjudged_ended number={pull.number} check={name}")

    async def _post_left(
        self, repository: Repository, pull: Pull, version: str, ended: Mapping[str, Ended]
    ) -> set[str] | None:
        """Post the own error of each check of `ended` and the aggregate, as the repository's `statuses` names them or
        named them when the check ended (`_judge_left`). The aggregate names the checks of this head the ledger knows as
        not passed. No report reads GitHub (ADR-4550).

        The answer is the contexts that get no report: where the ledger does not prove that nobody else has anything
        for the context on the commit (`_alone`), an end posted now could stand over the result or the running check of
        another pull request, and GitHub never reopens a check run. What stands there stays, at worst `pending`, and no
        other head is asked for anything: its status once more could go over the result of a third one that closed
        (Review 2 of #4658). Of left decisions that share a context alone, the last one posts its end.
        None when GitHub did not take a report now, also while the hub's record cannot tell yet what became of a check
        run asked for: a later poll posts it."""
        words: list[tuple[str, str, str]] = []
        for name, (_attempt, state, _tries, _final, reason, status, _pending, _ordered, own, _whole) in sorted(
            ended.items()
        ):
            if repository.per_check or own:
                text = describe(state, reason, 0, None) if status is None else status
                words.append((f"agent/{name}", STATUS_OF[state], text))
        if repository.aggregated or any(end[9] for end in ended.values()):
            place = (repository.key, pull.number, pull.head_sha, version)
            known = {key[4]: end[1] for key, end in self.ended_runs.items() if key[:4] == place and end[6] is None}
            known |= {name: end[1] for name, end in ended.items()}
            checks = sorted((name, how) for name, how in known.items() if how != "passed")
            state = aggregate.aggregate(checks, held=False)[0]
            named = ", ".join(f"{name} ({aggregate.WORDS[how]})" for name, how in checks)
            words.append((aggregate.CONTEXT, state, aggregate.shorten(f"not passed: {named}")))
        taken, silent, number = True, set[str](), pull.number
        for context, state, text in words:
            said, now = stamped(version, text), self.clock()
            # decided now, so it is no saved result
            item = Leftover(repository, pull.head_sha, context, state, said, None, now, party=number, alone=True)
            if not self._alone(item, number):
                silent.add(context)
                continue
            if not self._vouched(repository, number, pull.head_sha, set(ended)):
                taken = False
                continue
            self.leftovers.append(item)  # not `_leave`: a full list would drop the last word of another head for it
            await self._flush(item)
            if item in self.leftovers:
                self.leftovers.remove(item)  # the ledger keeps the decision: posted again on the next poll
                taken = False
        return silent if taken else None

    def _waits(
        self, repository: Repository, number: int, sha: str, version: str | None = None, name: str | None = None
    ) -> bool:
        """An ended run of an earlier start for this head (and definition and check, when named) whose retry decision
        still waits for the hub's schedule (`ended` with `pending`): the restarted controller follows the head for it,
        also a draft without the label `ci`, so `_new_run` restores the decision and `_judge` decides (Review 1 of
        #1181) - only for the base's current definition (`version`), the only one `_new_run` restores. Asked without a
        check, to follow the head, one queued or ordered for a start of ADR-4463 alone gives no reason (`PollOnly`):
        `_judge_left` decides that one from the ledger."""
        marks = self.poll_only.get((repository.key, number))
        left = marks.runs | marks.ordered if marks is not None and marks.sha == sha and name is None else set[str]()
        return any(
            key[:3] == (repository.key, number, sha)
            and key[4] not in left
            and (version is None or key[3] == version)
            and (name is None or key[4] == name)
            and found[6] is not None
            for key, found in self.ended_runs.items()
        )

    async def _waiting_version(self, repository: Repository, pull: Pull) -> str | None:
        """For a pull request that is not followed: when its current head has an ended run of an earlier start whose
        retry decision waits, the digest of the base's current definition (`_definition`); a waiting decision of another
        definition can never be restored and ends with `NEW_DEFINITION` (`_end_waiting`). None when none waits or the
        definition could not be read (asked again on the next poll)."""
        if not self._waits(repository, pull.number, pull.head_sha):
            return None
        read, raw = await self._definition(repository, pull.base_ref)
        if not read:
            return None
        version = version_of(raw)
        self._end_waiting(repository, pull.number, pull.head_sha, NEW_DEFINITION, keep=version)
        return version

    def _new_run(self, head: Head, check: Check, now: float) -> Run:
        """A run of `check` for the head. A restarted controller knows the key of a run of the same head and definition
        that ended under an earlier start (`ended_runs`, Review 1 round 3 of #1061): an unordered run (a check
        queued again after the restart) whose earlier run ended for good - `passed`, `failed`, `timed_out`, `cancelled`
        or a final `error` - is restored as ended with its status (the description the end owes) and starts nothing
        until a new command names it, also when the runner no longer keeps its key; it takes the schedule's count and
        judgement of the ended one (`Run.tries`, `Run.final`, Review 1 round 4), so a restart never gives a check a
        fresh budget of runs. An `error` end whose retry decision still waited for the hub's schedule (`pending`,
        Review 1 round 11) is restored with that decision waiting (`Run.awaiting`, the rest of `UNJUDGED_KEEP_S` from
        its end), so it is judged - never started afresh under its first key, never audited twice. A run a person's new
        command orders takes the next key, so it runs anew and never joins the old end: only when its status is `error`
        (`error` or `cancelled`) - as within one run of the controller (`_order_again`), or whatever its end when a
        member's rerun names it (`runs_again`), which never starts under the first key. The same holds for a run from
        before the head or its definition was left and came back (`left_runs`), except that a check that passed is not
        run again by a plain start.

        The statuses that waited for the ended run's last word stay with the new one, whatever `statuses` names now
        (`Run.own`, `Head.whole`).

        A run made here never takes the release of an earlier one (`Exemption`): only an admin's order that still waits
        releases it."""
        orders = self._open_orders(head, check)
        ordered = orders_check(check, orders)
        run = Run(check, now, want=("pending", "queued"))
        if ordered:
            self._order_run(head, run, orders)
        key = (head.repository.key, head.number, head.sha, head.version, check.name)
        found, left = self.ended_runs.pop(key, None), self.left_runs.get(key)
        if found is not None:
            attempt, state, tries, final, reason, status, pending, was_ordered, run.own, whole = found
            head.whole = head.whole or whole
            # a person's new command after a restart runs a check again only after an `error` - whether the command was
            # read before or after the head was accepted again (Review 1 round 11) - under the next key so the runner
            # never joins the old end (a `cancelled` end has the status `error` too)
            again = ordered and (STATUS_OF[state] == "error" or runs_again(check, orders))
            run.attempt = attempt
            if again:
                run.attempt = self._next_attempt(head, run)
                self.log(f"ci.check_ordered_again number={head.number} check={check.name}")
            else:
                run.tries, run.final = tries, final
            if not again and pending is not None:
                # the end was audited before the restart; only its retry decision waited: it waits on, for the rest
                # of its limit, and is judged by the hub's schedule (`_judge`); one a command had ordered stays ordered,
                # so its run again is not paused on a draft without the label `ci`
                run.ordered = ordered or was_ordered
                run.state, run.reason, run.audited, run.saved = state, reason, True, True
                shown = (STATUS_OF[state], status if status is not None else describe(state, reason, 0, None))
                run.want = shown
                waited = min(max(0.0, self.wall() - pending), UNJUDGED_KEEP_S)
                self._await(run, self.clock() - waited, pending, shown)
            elif not again and (state in ENDED_FOR_GOOD or state == "cancelled" or final):
                # a check no command names that ended for good before the restart - a final `error` (Review 1 round 5),
                # a `cancelled`, which the retry schedule never runs again, or a `failure` or `success` (a light check
                # whose run again passed or failed): it stays ended - no start, so no runner that forgot its key (more
                # than an hour later, or after a reboot) runs it afresh; its status stays (`status`, the description
                # the end owes, `Run.want`), unless another controller reported since (`Run.saved`)
                run.state, run.reason, run.audited, run.saved = state, reason, True, True
                if status is not None:
                    run.want = (STATUS_OF[state], status)
                else:
                    run.want = (STATUS_OF[state], describe(state, reason, 0, None))
                    self._name_attempts(run)
        else:
            run.attempt = 0 if left is None else left[0]  # the last run's key: never the end of an earlier one
        self._drop_release(head, check.name)
        self._say_cut(head, run)
        if found is None and ordered:
            self._renew_key(head, run, orders)
        return run

    def _save_ledger(self) -> bool:
        """Write the ledger when it changed: every followed head with an open check, every orphan not decided yet,
        every cancel the runner has not taken and the manual commands, handled and pending (atomically, mode 0600; a
        failed write is logged and tried again). A head whose runs all ended - also one whose only unfinished run is an
        `error` end with a waiting retry decision, which `ended` keeps - has no entry (Review 1 round 12 of #1061).
        Whether the file holds the state now: `_spend` starts nothing without it."""
        heads = [self._entry(head) for head in self.heads.values() if any(run.state not in FINAL for run in head.runs)]
        heads += [orphan.entry() for orphan in self.orphans]
        orders = [
            {"id": ident, "repo": repo, "number": number, "sha": sha, "names": list(names)}
            for ident, (repo, number, sha, names) in self.handled.items()
        ]
        pending = [
            {"repo": repo, "number": number, "sha": sha, "names": sorted(names)}
            for (repo, number), (sha, names) in self.pending.items()
        ]
        data: dict[str, Any] = {
            "heads": heads,
            "cancels": self.cancels,
            "orders": orders,
            "pending": pending,
            "seeding": sorted(self.seeding),
            # always there: a ledger without it is one of an older start, which cannot tell (`_load_parties`)
            "parties": [
                [*key, [[number, sorted(names)] for number, names in sorted(known.items())]]
                for key, known in sorted(self.parties.items())
            ],
        }
        # until the first list of the repository's pull requests (`_mark_unproven`), absent while empty
        data |= {"unproven": sorted(self.unproven)} if self.unproven else {}
        if self.gated:  # ADR-1145 (`_gate`); absent while empty, as in a ledger of an older start
            data["gated"] = [[repo, number, sha] for repo, number, sha in self.gated]
        if self.past_review:  # ADR-4463; absent while empty, as in a ledger of an older start
            data["past_review"] = [found.entry(key) for key, found in self.past_review.items()]
        if self.bearers:  # ADR-4463; absent while empty, as in a ledger of an older start
            data["bearers"] = [[*key, sha, [*map(list, named.items())]] for key, (sha, named) in self.bearers.items()]
        data |= self._opened_entry()
        if self.poll_only:  # ADR-4463; absent while empty, as in a ledger of an older start
            data["poll_only"] = [found.entry(key) for key, found in self.poll_only.items()]
        if self.start_intents:  # step 2b (`_starts`); absent while empty, as in a ledger of an older start
            data["starts"] = [intent.entry(ident) for ident, intent in self.start_intents.items()]
        ended = self._ended_entries()
        if ended:  # absent while no ended run needs its key kept (and in a ledger of an older start)
            data["ended"] = ended
        left = self._left_waiting()
        if left:  # their marks may go before the decision does (`_pull`); absent while none waits
            data["left_ends"] = [[*key] for key in left]
        for key in [key for key, found in self.left_runs.items() if self.wall() - found[2] >= LEFT_KEEP_S]:
            del self.left_runs[key]
        if self.left_runs:  # absent while empty, as in a ledger of an older start
            data["left"] = [[*key, *found] for key, found in sorted(self.left_runs.items())]
        text = json.dumps(data, sort_keys=True)
        if text == self.ledger_text:
            return True
        named, marks = self._named(), self._marks()
        try:
            self._replace_ledger(text)
        except OSError as error:
            self.log(f"ci.ledger_unwritable error={type(error).__name__}")
            self.ledger_text = None  # the file may be the old one or this one: only the next whole write says which
            self.written, self.marked = self.written & named, self.marked | marks
            return False
        self.ledger_text, self.written, self.marked = text, named, marks
        return True

    def _replace_ledger(self, text: str) -> None:
        """Put `text` in the place of the ledger's file as one step (`_save_ledger`); an `OSError` says it may not be
        there."""
        descriptor, temporary = tempfile.mkstemp(prefix=f".{LEDGER}.", dir=self.config.spool)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())  # a power cut leaves the old ledger or the new one, never an empty one
            os.replace(temporary, self.ledger)
            directory = os.open(self.config.spool, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)  # the new name as well: `_spend` starts a check on the word of this file
            finally:
                os.close(directory)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise

    async def _settle(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """Decide on the orphans of `repository` with its complete list of open pull requests: an orphan whose pull
        request is closed, whose pull request has a newer head, whose head is refused now or whose base changed the
        definition ends (`_end_orphan`: its checks are cancelled in the runner; unless its pull request closed, the
        statuses of its open checks become `error`); one whose head is not followed yet (its acceptance is asked again)
        waits; the head takes it over when it is accepted, before any run is created (`_grow`, `_adopt`)."""
        current = {pull.number: pull for pull in pulls}
        kept: list[Orphan] = []
        for orphan in self.orphans:
            if orphan.repo.lower() != repository.key:
                kept.append(orphan)
                continue
            pull = current.get(orphan.number)
            head = self.heads.get((repository.key, orphan.number))
            if pull is None:
                await self._end_orphan(repository, orphan, "closed", None)
            elif pull.head_sha != orphan.sha:
                await self._end_orphan(repository, orphan, "superseded", NEWER_HEAD)
            elif self.refused.get((repository.key, orphan.number)) == orphan.sha:
                await self._end_orphan(repository, orphan, "stopped", NOT_CHECKED)
            elif head is None or head.sha != orphan.sha or head.version == orphan.version:
                # not followed (yet): also an orphan with paused light checks only of a draft without the label `ci`
                # stays, keeping its `attempts`, until the label, ready for review or a command attributes the head
                # (`_orphaned` lets only a live orphan attribute such a draft) or it ends as above. The head takes it
                # over in `_grow` (`_adopt`) before any run is created, also when its archive failed before.
                kept.append(orphan)
            else:
                await self._end_orphan(repository, orphan, "superseded", NEW_DEFINITION)
        self.orphans = kept

    def _resume(self, head: Head, orphan: Orphan) -> None:
        """The head an earlier start followed is followed again under the same definition: each of its queued checks
        that the earlier start had started takes that check back (the runner's check keeps its VM and is read on the
        next tick; one the runner no longer knows ends `error`, `runner_restarted`). Every open check of the orphan that
        this start has no run for comes back as well - one a person's manual command had ordered (ADR-889: a
        restart never applies the command again), one of a draft without the label `ci`: a started one with its
        result, a queued one queued again (held or paused as its head says) - so none stays `pending`. A head that got
        no run of its own in this start (a draft without the label `ci`) takes the time its checks were queued from the
        ledger, else now: the runner refuses a report without it (`area.TIME`, Review 2 of #895)."""
        if not head.queued_at:
            head.queued_at = orphan.queued_at or format_time(datetime.fromtimestamp(self.wall(), UTC))
        started = {name: check_id for name, check_id in orphan.checks if check_id is not None}
        names = {name for name, _check_id in orphan.checks}
        known = {run.check.name for run in head.runs}
        attempts = dict(orphan.attempts)
        head.runs.extend(
            Run(check, self.clock(), want=("pending", "queued"), ordered=check.name in orphan.ordered)
            for check in head.checks
            if check.name in names and check.name not in known
        )
        tries, waits = dict(orphan.tries), dict(orphan.waits)
        again = {name: (reason, of) for name, reason, of in orphan.again}
        head.whole = head.whole or orphan.whole
        for run in head.runs:
            run.own = run.own or run.check.name in orphan.own
            self._say_cut(head, run)
            run.attempt = max(run.attempt, attempts.get(run.check.name, 0))
            run.tries = max(run.tries, tries.get(run.check.name, 0))
            until = waits.get(run.check.name)
            if until is not None and run.state == "queued" and run.not_before is None:
                # the hub's backoff from before the restart, on the wall clock: the rest of it is still waited, at
                # most the contract's largest backoff (a wall clock set back, or a ledger value no schedule gave)
                rest = min(max(0.0, until - self.wall()), float(BACKOFF_MAX_S))
                run.not_before_wall = self.wall() + rest
                run.not_before = self.clock() + rest
            if run.check.name in again and run.state == "queued" and run.again is None:
                run.again = again[run.check.name]
                run.want = again_status(run)  # the same "retry N/M after REASON" as before the restart
        for run in head.runs:
            check_id = started.get(run.check.name)
            if run.state == "queued" and check_id is not None:
                run.check_id, run.started_at, run.state = check_id, self.clock(), "running"
                run.want = ("pending", "running")
            elif run.state == "queued" and run.check.name in orphan.unsure:
                run.unsure = True
        self.log(f"ci.orphan_resumed number={head.number} checks={len(started)}")

    async def _end_orphan(self, repository: Repository, orphan: Orphan, reason: str, note: str | None) -> None:
        """End a head of the ledger that is no longer checked (`_settle`): cancel each of its started checks in the
        runner (`_cancel`) and, with a `note` (a newer head or definition superseded it, or it is refused now), post
        `error` with `note` on the contexts of its open checks and the aggregate, as the repository's `statuses` names
        them - the own context of an older controller's heavy check in every setting (`Orphan.own`) -, again on later
        ticks until GitHub takes it (`leftovers`). The ledger holds open checks only, so a check that ended keeps its
        final status. The keys its checks used are remembered (`left_runs`)."""
        attempts = dict(orphan.attempts)
        for name, check_id in orphan.checks:
            if check_id is not None or name in attempts or name in orphan.unsure:
                left = (repository.key, orphan.number, orphan.sha, orphan.version, name)
                self._leave_run(left, attempts.get(name, 0), "error")
            if check_id is not None:
                await self._cancel(check_id, reason)
        if note is not None:
            # every context the earlier start posted for an open check: per check, and the own status an older
            # controller posted of a heavy check also with `statuses` = `aggregate` (`Orphan.own`). A status `statuses`
            # no longer names, which the head only went on with (`Orphan.carried`), and such an aggregate end only
            # where they are nobody else's on the commit (`_beside`), also at every repeat (`Leftover.alone`). An entry
            # written while `statuses` still named the check has no `carried` yet: where `statuses` changed with this
            # very restart its own statuses are such ones too, unless the ledger cannot tell who reported (number 0),
            # which keeps the last word of an older controller's heavy check
            carried: set[str] = set()
            if not repository.per_check:
                told = 0 not in self.parties.get((repository.key, orphan.sha), {})
                carried = set(orphan.carried) | (set(orphan.own) if told else set())
            beside = {name for name in carried if self._beside(repository, orphan.number, orphan.sha, name)}
            contexts = [
                f"agent/{name}"
                for name, _check_id in orphan.checks
                if repository.per_check or (name in orphan.own and name not in beside)
            ]
            whole = orphan.whole and not self._beside(repository, orphan.number, orphan.sha, None)
            contexts += [aggregate.CONTEXT] if repository.aggregated or whole else []
            description = stamped(orphan.version, note)
            for context in contexts:
                check = check_named(context)
                item = Leftover(
                    repository,
                    orphan.sha,
                    context,
                    "error",
                    description,
                    orphan.link,
                    self.clock(),
                    party=orphan.number,
                    alone=not repository.aggregated if check is None else check in carried,
                )
                if not self._reported(item, orphan.number) and not self._yields(item, orphan.number):
                    self._leave(item)
                    await self._flush(item)
        self.log(f"ci.orphan_ended number={orphan.number} reason={reason}")

    async def _end_heavy(self, head: Head) -> None:
        """End what a controller from before ADR-4552 left of the heavy checks of a head now accepted under the same
        definition, before the head takes its own checks back (`_adopt`): a started one is cancelled in the runner, so
        it keeps no VM, and one that was queued, ran or waited for its retry decision gets the last word `NO_HEAVY`.
        A decision that waited under another definition is no heavy check's: it ends `NEW_DEFINITION` first, so a light
        check the definition dropped is not told that heavy checks never run."""
        names = frozenset(check.name for check in head.checks)
        for index, orphan in enumerate(self.orphans):
            same = (orphan.repo.lower(), orphan.number, orphan.sha) == (head.repository.key, head.number, head.sha)
            left = tuple(check for check in orphan.checks if check[0] not in names)
            if same and orphan.version == head.version and left:
                kept = tuple(check for check in orphan.checks if check[0] in names)
                self.orphans[index] = replace(orphan, checks=kept)
                await self._end_orphan(head.repository, replace(orphan, checks=left), "stopped", NO_HEAVY)
        self.orphans = [orphan for orphan in self.orphans if orphan.checks]
        self._end_waiting(head.repository, head.number, head.sha, NEW_DEFINITION, keep=head.version)
        self._end_waiting(head.repository, head.number, head.sha, NO_HEAVY, keep=head.version, names=names)

    async def _cancel(self, check_id: str, reason: str) -> None:
        """Cancel a check in the runner; a cancel the runner did not take is sent again every tick (`cancels`)."""
        self.cancels.setdefault(check_id, reason)
        await self._send_cancels(check_id)

    async def _send_cancels(self, only: str | None = None) -> None:
        """Send the cancels (`cancels`), or `only` that one: each stays until the runner takes it, or answers that it
        no longer knows the check (`not_found`: nothing of it runs) or refuses it for good (logged)."""
        for check_id in list(self.cancels) if only is None else [only]:
            try:
                await self._call("cancel", check_id=check_id, reason=self.cancels[check_id])
            except LinkDown:
                continue  # the runner is away: its check may still hold its VM, so the cancel is sent again
            except LinkRefused as refused:
                if refused.code != "not_found":
                    self.log(f"ci.cancel_refused check_id={check_id} code={refused.code}")
            del self.cancels[check_id]

    async def _releases(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """Module docstring step 6: open the release pull request of each rule that has none open and whose head
        branch has commits the base branch lacks. `pulls` is the complete list of the open pull requests (`open_pulls`
        fails rather than answer part of it)."""
        for index, (head_ref, base_ref) in enumerate(repository.releases):
            rule = (repository.key, head_ref, base_ref)
            fits = (pull for pull in pulls if pull.same_repository and (pull.head_ref, pull.base_ref) == rule[1:])
            found = next(fits, None)
            if found is not None:
                self.missing.discard(rule)
                await self._register_release(repository, rule, found.number, found.head_sha)
                continue
            try:
                ahead = await self.github.ahead(repository, base_ref, head_ref)
            except GitHubUnavailable as error:
                self.metrics.github["release_compare"] += 1
                self.log(f"ci.github_failed call=release_compare error={error.kind}")
                continue
            if ahead is None:
                self.metrics.releases["branch_missing"] += 1
                if rule not in self.missing:
                    self.missing.add(rule)
                    self.log(f"ci.release_branch_missing rule={index}")
                continue
            self.missing.discard(rule)
            if ahead == 0:
                continue
            try:
                number = await self.github.open_release(
                    repository,
                    head_ref,
                    base_ref,
                    title=release_title(head_ref, base_ref),
                    body=release_body(head_ref, base_ref, ahead),
                )
            except GitHubUnavailable as error:
                self.metrics.github["release_open"] += 1
                self.log(f"ci.github_failed call=release_open error={error.kind}")
                if error.kind in ANSWER_LOST:
                    self.opened[rule] = 0  # the next list says whether it is there
                continue
            self.opened[rule] = number
            self.metrics.releases["opened"] += 1
            self.log(f"ci.release_opened number={number} commits={ahead} task_id={repository.task_id}")
            try:
                head = await self.github.head_of(repository, number)
            except GitHubUnavailable:
                continue  # the next poll registers it from the list
            if head is not None:
                await self._register_release(repository, rule, number, head)

    async def _register_release(self, repository: Repository, rule: ReleaseRule, number: int, head: str) -> None:
        """Hand the open release pull request `number` of `rule` to the runner, which registers it at the hub for the
        repository's fixed task (op `release`, ADR-4675), when this controller opened it (`opened`) and it is not
        registered yet. A runner or a hub that does not take it now is asked again after a growing wait
        (`release_waits`); an older runner does not know the operation, so it takes it once it is newer."""
        opened = self.opened.get(rule)
        if opened is None:
            return
        if opened not in (0, number):
            del self.opened[rule]  # another one of the same branches, which somebody else opened
            return
        failed, due = self.release_waits.get((rule, number), (0, 0.0))
        if failed and self.clock() < due:
            return
        fixed = {name: getattr(repository, name) for name in ("org_id", "wg_id", "task_id", "session_id")}
        try:
            await self._call("release", owner=fixed, repo=repository.repo, number=number, sha=head)
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.release_unregistered number={number} error={getattr(error, 'code', type(error).__name__)}")
            wait = min(RELEASE_WAIT_MAX_S, RELEASE_WAIT_S * 2 ** min(failed, 20))
            self.release_waits[rule, number] = (failed + 1, self.clock() + wait)
            return
        del self.opened[rule]
        self.release_waits.pop((rule, number), None)
        self.log(f"ci.release_registered number={number}")

    async def _close_gone(self, repository: Repository, open_numbers: set[int]) -> None:
        for key, head in list(self.heads.items()):
            if head.repository.key == repository.key and head.number not in open_numbers:
                await self._end_head(head, "closed")
                del self.heads[key]
        for key in [key for key in self.refused if key[0] == repository.key and key[1] not in open_numbers]:
            del self.refused[key]
        self.unattributed -= {
            key for key in self.unattributed if key[0] == repository.key and key[1] not in open_numbers
        }
        for key in [key for key in self.pending if key[0] == repository.key and key[1] not in open_numbers]:
            del self.pending[key]
        for key in [key for key in self.bearers if key[0] == repository.key and key[1] not in open_numbers]:
            del self.bearers[key]
        for key in [key for key in self.poll_only if key[0] == repository.key and key[1] not in open_numbers]:
            del self.poll_only[key]
        for key in [key for key in self.unfollowed if key[0] == repository.key and key[1] not in open_numbers]:
            del self.unfollowed[key]

    async def _orders(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """Take the new manual commands of the repository (ADR-889, `AppGitHub.orders`): each names exactly one head; a
        command for a head that is not the current head of an open pull request starts nothing. A command is applied
        once: the ledger keeps every handled one (`handled`) for as long as the read of the newest comments still
        returns it - also while its head is not the current head, since a pull request that is closed and reopened, or a
        head pushed over and pushed back, makes it current again - so a restart never applies one again (module
        docstring, step 2a). A handled command a complete read no longer returns can never be read again and is
        forgotten; a failed read forgets nothing. An incomplete read (`Commands.complete` False: a comment could not be
        judged, logged once with `ci.order_unjudged`) forgets nothing either and ends no seeding, but its judged
        commands apply - `seen` and `handled` keep any of them from applying twice - except while the repository is
        seeding, where nothing applies. The checks start through `_grow` once the head is followed.

        While the hub offers the start as an action (`comments_end`) no command starts anything, so the comments are
        not read at all; the repository seeds instead, so after the way back the first read marks every command written
        until then handled and none of them applies (ADR-2032 S10, #3054)."""
        if self.commands is None:
            return
        offered = self.comments_end  # `_read_starts` below may change it
        if offered:
            self.seeding.add(repository.key)  # no comment starts anything: what is written now never applies later
            return
        try:
            read = await self.commands(repository)
        except GitHubUnavailable as error:
            self.metrics.github["orders"] += 1
            self.log(f"ci.github_failed call=orders error={error.kind}")
            return
        self._log_unjudged(read)
        found = read.orders
        heads = {pull.number: pull.head_sha for pull in pulls}
        if not self._reconcile(repository, read):
            return
        for order in sorted(found, key=lambda order: order.comment_id):
            if order.comment_id in self.seen:
                continue
            fresh = self.comments_end is False and not self.comments_fresh
            if heads.get(order.number) != order.sha:
                if fresh and order.comment_id not in self.dropped:
                    await self._read_starts(fresh=True)  # read once, when the command is new: the read may rest
                self._other_head(repository, order)
                continue
            if fresh:
                await self._read_starts(fresh=True)  # the runner's read may rest from before the activation
            if self.comments_end is None:
                continue  # not marked seen: the next poll reads the hub's starts again (`_read_starts`)
            self._handle(repository, order)
            if self.comments_end:
                self.log(f"ci.order_dropped number={order.number} reason=start_action")
                continue
            if not order.names:  # it once meant every heavy check, and none runs in the CI (ADR-4552)
                self.log(f"ci.order_dropped number={order.number} reason=no_heavy_checks")
                continue
            self._add_pending((repository.key, order.number), order.sha, order.names)
            self._bear((repository.key, order.number), order.sha, order.names, None)
            self.log(f"ci.order number={order.number} checks={len(order.names)}")

    def _other_head(self, repository: Repository, order: Order) -> None:
        """A new command of a head that is not the current head of its open pull request (`_orders`). While the action
        is on (`comments_end`) no command starts anything, also this one: it is handled now, so it never applies after
        the way back once its head is current again. Otherwise it is not applied and not marked seen: the head may be
        newer than this poll's list of pull requests (a push and its command between the two reads), so the command
        applies once its head is listed. While the read failed (`comments_end` None) it stays out of `dropped` as well,
        so the next poll reads afresh for it again."""
        if self.comments_end:
            self._handle(repository, order)
            self.log(f"ci.order_dropped number={order.number} reason=start_action")
            return
        if self.comments_end is None:
            return
        if order.comment_id not in self.dropped:
            self.dropped[order.comment_id] = None
            while len(self.dropped) > ORDERS_SEEN_MAX:
                del self.dropped[next(iter(self.dropped))]
            self.log(f"ci.order_dropped number={order.number} reason=not_the_head")

    def _handle(self, repository: Repository, order: Order) -> None:
        """Mark a command seen and handled in the ledger (`_orders`), so no later poll or restart applies it."""
        self.seen[order.comment_id] = None
        while len(self.seen) > ORDERS_SEEN_MAX:
            del self.seen[next(iter(self.seen))]
        self.handled[order.comment_id] = (repository.key, order.number, order.sha, order.names)
        while len(self.handled) > ORDERS_SEEN_MAX:
            del self.handled[next(iter(self.handled))]

    def _add_pending(
        self,
        key: tuple[str, int],
        sha: str,
        names: tuple[str, ...],
        served: tuple[str, ...] = (),
        *,
        poll_only: bool = False,
    ) -> None:
        """A manual start of `sha` - a comment's command (`_orders`) or a hub's start the hub confirmed taken
        (`_start_end`) - as a pending command: its names join those pending for
        the same head; a pending command of another head is replaced, since a command names exactly one head. A check it
        orders is asked for anew, so the mark of a run that fulfilled the older orders (`SERVED`) goes; the mark of any
        other check stays. A check of `served` began
        after this start came (`StartIntent.served`), so it is fulfilled from the first, unless an order still open came
        after that run. Every name stays, since each counts again under a changed definition of the base; a rerun a run
        fulfilled is marked alone (`SERVED` and `AGAIN`) where a plain order of the check is open. `poll_only`: a start
        of ADR-4463 gave the names (`PollOnly.orders`); any other order of the same name takes them out."""
        found, old = self.pending.get(key, (sha, set()))
        merged = set(old) if found == sha else set()
        new, marks = set(names), set[str]()
        self._mark_orders(key, sha, new, merged if poll_only else None)
        marked = {name.removeprefix(SERVED).removeprefix(AGAIN) for name in merged if name.startswith(SERVED)}
        for check in marked | set(served):
            mark, again = SERVED + check, AGAIN + check
            asks = {check, ALL_LIGHT, *(before + check for before in MARKS)}
            if not new & asks:
                continue
            if check in served:
                if not merged & asks:
                    marks.add(mark)
                elif mark not in merged and again in new - merged:
                    marks.add(SERVED + again)
            else:
                if again in new:
                    merged.discard(SERVED + again)
                elif mark in merged and again in merged:
                    marks.add(SERVED + again)
                merged.discard(mark)
        self.pending[key] = (sha, merged | new | marks)

    def _mark_orders(self, key: tuple[str, int], sha: str, names: set[str], waiting: set[str] | None) -> None:
        """`PollOnly.orders` of the head after new orders `names`: with `waiting`, the orders pending before, those of a
        start of ADR-4463, which join except where a command or an ordinary start asked for the same already; without
        (None), those of another order."""
        kept = self.poll_only.get(key)
        if kept is None or kept.sha != sha:
            if waiting is None:
                return
            kept = self.poll_only[key] = PollOnly(sha)
            while len(self.poll_only) > ORDERS_SEEN_MAX:
                del self.poll_only[next(iter(self.poll_only))]
        if waiting is None:
            kept.orders -= names
        else:
            kept.orders |= {name for name in names if name not in waiting}

    def _others_wait(self, key: tuple[str, int], sha: str, names: set[str]) -> bool:
        """Whether a command or an ordinary start is among the pending orders `names` of the head (`PollOnly`)."""
        kept = self.poll_only.get(key)
        return kept is None or kept.sha != sha or not all(kept.covers(name) for name in names)

    def _mark_run(self, head: Head, check: Check, *, queued: bool) -> None:
        """An order names the check: its run is for starts of ADR-4463 alone (`PollOnly.runs`) when one of theirs
        `queued` it now and no other order names it; any other order takes it out."""
        kept = self.poll_only.get((head.repository.key, head.number))
        if kept is None or kept.sha != head.sha:
            return
        others = {name for name in self._open_orders(head, check) if not kept.covers(name)}
        if orders_check(check, others):
            kept.runs.discard(check.name)
        elif queued:
            kept.runs.add(check.name)

    def _order_run(self, head: Head, run: Run, orders: set[str]) -> None:
        """`orders` name the check of the run, so it counts as ordered (`Run.ordered`): by starts of ADR-4463 alone
        (`PollOnly.ordered`) while no other order named it, now or before."""
        kept, name = self.poll_only.get((head.repository.key, head.number)), run.check.name
        if kept is not None and kept.sha == head.sha:
            if orders_check(run.check, {order for order in orders if not kept.covers(order)}):
                kept.ordered.discard(name)
            elif not run.ordered:
                kept.ordered.add(name)
        run.ordered = True

    def _for_poll_only(self, head: Head, run: Run) -> bool:
        """The run was queued for starts of ADR-4463 alone, so no Review 1 comment is read for it and no draft followed
        (`PollOnly.runs`)."""
        kept = self.poll_only.get((head.repository.key, head.number))
        return kept is not None and kept.sha == head.sha and run.check.name in kept.runs

    def _reconcile(self, repository: Repository, read: Commands) -> bool:
        """Bring the handled commands of the repository in line with a successful read (`_orders`): a complete read
        forgets the handled ones it no longer returns (`_forget`) and, while the repository is seeding, seeds (`_seed`);
        an incomplete one does neither. True when the read's new commands apply now: never while seeding."""
        if read.complete:
            self._forget(repository, {order.comment_id for order in read.orders})
        if repository.key not in self.seeding:
            return True
        if read.complete:
            self._seed(repository, read.orders)
        return False

    def _log_unjudged(self, read: Commands) -> None:
        """Log each comment the read could not judge once (`ci.order_unjudged`, `unjudged`)."""
        for ident in read.unjudged:
            if ident not in self.unjudged:
                self.unjudged[ident] = None
                while len(self.unjudged) > ORDERS_SEEN_MAX:
                    del self.unjudged[next(iter(self.unjudged))]
                self.log(f"ci.order_unjudged comment={'unknown' if ident is None else ident}")

    def _forget(self, repository: Repository, returned: set[int]) -> None:
        """Forget the handled commands of the repository that a successful and complete read of its newest comments no
        longer returns: they can never be read again, so no restart can apply them (`_reconcile`)."""
        for ident, (repo, _number, _sha, _names) in list(self.handled.items()):
            if repo == repository.key and ident not in returned:
                del self.handled[ident]

    def _seed(self, repository: Repository, found: Sequence[Order]) -> None:
        """The first successful and complete read of the repository's commands after a ledger without `orders`
        (`seeding`, `_reconcile`): every command it returns is marked handled without being applied, so the deploy
        replays none (Review 2 of #895)."""
        self.seeding.discard(repository.key)
        for order in sorted(found, key=lambda order: order.comment_id):
            self.seen[order.comment_id] = None
            self.handled[order.comment_id] = (repository.key, order.number, order.sha, order.names)
        while len(self.seen) > ORDERS_SEEN_MAX:
            del self.seen[next(iter(self.seen))]
        while len(self.handled) > ORDERS_SEEN_MAX:
            del self.handled[next(iter(self.handled))]
        self.log(f"ci.orders_seeded commands={len(found)}")

    async def _read_starts(self, *, fresh: bool = False) -> list[Mapping[str, Any]] | None:
        """The open starts of the hub (step 2b of the module docstring), once per poll through the runner (`starts`):
        those of the workgroups the device is assigned to whose head is still the head of the open pull request. None
        while the runner cannot read them (`unknown_op`: an older runner, logged once) or the read failed (asked again
        on the next poll). Each start says with `automatic` whether the hub ordered it itself (the runner's list
        `automatic`, ADR-3419), None while the answer has no such list. The hub lists its own starts in `starts` too,
        for a controller from before that list; here each counts once, as the hub's, and none becomes a member's.

        The read also sets `comments_end`: True while the runner relays that the hub offers the start as an action (the
        answer's `action`, the hub's switch `ci_start_action`), None while the read failed, else False. `fresh` asks
        the runner to read the hub also while its read rests (`comments_fresh`). An admin's start past the review rule
        gets the moment it was given at the earliest (`given`, `_given`), from its age and the moment this read was
        asked for."""
        self.comments_end = False
        self.comments_fresh = fresh
        if not self.starts_on:
            return None
        asked = self.clock()
        try:
            answer = await (self._call("starts", fresh=True) if fresh else self._call("starts"))
        except LinkRefused as refused:
            if refused.code == "unknown_op":
                self.starts_on = False
                self.log("ci.starts_off reason=unknown_op")
            else:
                self.comments_end = None
            return None
        except LinkDown:
            self.comments_end = None
            return None
        self.comments_end = answer.get("action") is True
        found, automatic = answer.get("starts"), answer.get("automatic")
        if not isinstance(found, list):
            return None
        # an older hub or runner names no such list: then a start of `starts` may be one the hub ordered itself
        listed, others = (automatic, False) if isinstance(automatic, list) else ([], None)
        own = [start for start in listed if isinstance(start, Mapping)]
        idents = [start.get("id") for start in own]
        # an older runner relays no such list; a session's stand apart from a member's only for an older controller
        reruns = [answer.get(name) for name in ("reruns", "session_reruns")]
        again = [start for some in reruns if isinstance(some, list) for start in some if isinstance(start, Mapping)]
        # an admin's starts past the review rule stand apart, so an older controller never takes and holds one
        past = answer.get("past_review")
        over = [start for start in past if isinstance(start, Mapping)] if isinstance(past, list) else []
        # so do the others the hub refused before ADR-4463, for which an older controller would read GitHub
        added = answer.get("poll_only")
        polled = [start for start in added if isinstance(start, Mapping)] if isinstance(added, list) else []
        return [
            *(
                {**start, "automatic": others}
                for start in found
                if isinstance(start, Mapping) and start.get("id") not in idents
            ),
            *({**start, "automatic": True} for start in own),
            *({**start, "automatic": False, "rerun": True} for start in again),
            *(
                {**start, "automatic": False, "past_review": True, "given": _given(start.get("age_ms"), asked)}
                for start in over
            ),
            *({**start, "automatic": False, "poll_only": True} for start in polled),
        ]

    async def _unserved(self, starts: Sequence[Mapping[str, Any]]) -> None:
        """Report each start of a repository this controller does not serve once (`NOT_SERVED`), so the person reads
        within a poll that nothing may start; the hub keeps it open for another controller. Only the lists of ADR-4463
        carry one: every hub that has them takes the report. One it did not take is asked again on the next poll."""
        self.unserved &= {str(start.get("id")) for start in starts}
        for start in starts:
            ident, repo = start.get("id"), start.get("repo")
            if not isinstance(ident, str) or START_ID.fullmatch(ident) is None or ident in self.unserved:
                continue
            apart = start.get("poll_only") is True or start.get("past_review") is True
            if not apart or self.config.repository(str(repo)) is not None:
                continue
            try:
                await self._call("start_end", start_id=ident, outcome="refused", reason=NOT_SERVED)
            except LinkDown:
                return
            except LinkRefused as refused:
                if refused.code not in ("ended", "not_found", "request_invalid"):
                    continue
            self.unserved.add(ident)
            self.log("ci.start_unserved")

    async def _starts(
        self, repository: Repository, pulls: Sequence[Pull], starts: Sequence[Mapping[str, Any]] | None
    ) -> None:
        """Take the hub's starts of the repository (step 2b of the module docstring). A start the hub lists becomes an
        intent (`start_intents`, saved in the ledger) and nothing more; an intent whose end was never asked and that the
        hub no longer lists is dropped - another controller ended it, it expired, its head was pushed over or its pull
        request closed, all of which the hub decides from its own records, or it waits for its turn on the hub's page
        and becomes an intent again then (ADR-3419, point 6). Then each intent of the repository is settled
        (`_start_end`) against this poll's open pull requests `pulls`. `starts` is None when the read failed:
        then only an intent whose end was asked goes on. One whose end was not asked waits for the next read that
        succeeds, which says whether the hub still lists it and whether the hub ordered it itself (`_intend`); a start
        that expired meanwhile is no longer listed then, so the hub's expiry bounds this wait too. An admin's start past
        the review rule is not dropped with the page: it may only be displaced there, and what is known of it must not
        go. It is remembered until the hub has not listed it for `BYPASS_KEEP_S` after it was noted, and nothing is
        judged or asked for it before the hub lists it again, except the end of a revoked one (`StartIntent`)."""
        listed = {str(start.get("id")) for start in starts or []}
        for ident, intent in list(self.start_intents.items()):
            if starts is None or intent.repo != repository.key or ident in listed:
                continue  # what the hub lists, or nobody could read, is never forgotten
            old = self.clock() - intent.since >= BYPASS_KEEP_S
            if old if intent.past else intent.end is None:
                del self.start_intents[ident]
        for start in starts or []:
            if start.get("repo") == repository.key:
                self._intend(start)
        self._revoke_left(repository, pulls)  # the new ones as well, before anything is asked for them
        for ident, intent in list(self.start_intents.items()):
            if intent.repo == repository.key and (ident in listed or intent.end is not None):
                await self._start_end(ident, intent, pulls)
        self._save_ledger()

    def _revoke_left(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """A closed pull request, or a newer head, ends everything an admin's start passed over for the head that left,
        for good: the same head may come back, and what it then starts waits for its Review 1 or for a new start. The
        releases go (`past_review`), and every start whose end the hub has not confirmed is revoked, whether or not an
        earlier poll saw its head: a poll reads the starts before the pull requests, so this list is the younger one."""
        heads = {pull.number: pull.head_sha for pull in pulls}
        for kept in (self.past_review, self.cut):
            for key in [key for key in kept if key[0] == repository.key]:
                found = kept[key]
                if heads.get(key[1]) != (found.sha if isinstance(found, Exemption) else found[0]):
                    del kept[key]
        for intent in self.start_intents.values():
            if intent.past and intent.repo == repository.key and heads.get(intent.number) != intent.sha:
                self._revoke(intent)

    def _note_heads(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """Keep since when this controller sees each open pull request at its head without a break (`stood`)."""
        now = self.clock()
        began = now if self.began is None else self.began
        # a start of the very moment of the first poll stands, one of the moment of a list without its head does not
        came, known = self.stood.get(repository.key, (math.nextafter(began, -math.inf), {}))
        heads: dict[int, tuple[str, float]] = {}
        for pull in pulls:
            sha, gone = known.get(pull.number, ("", came))
            heads[pull.number] = (pull.head_sha, gone if sha == pull.head_sha else came)
        self.stood[repository.key] = (now, heads)

    def _stands(self, start: Mapping[str, Any]) -> bool:
        """Whether this controller saw the pull request at the start's head without a break since the hub took the
        start (`stood`). It may read a start late - it was not running, its read failed, or a full page did not show the
        start - and by then the pull request may have left and come back. The age the hub says the start has (`given`,
        `_given`) tells the two apart; without one nothing does, and the start is over. That an earlier list of the
        hub's starts did not show the start proves nothing: the hub leaves one out while its own records show another
        head. Another head is `_revoke_left`'s to see."""
        _came, heads = self.stood.get(str(start.get("repo")), (0.0, {}))
        sha, gone = heads.get(cast(int, start.get("number")), ("", 0.0))
        if sha != start.get("head_sha"):
            return True
        given = start.get("given")
        return isinstance(given, float) and given > gone

    def _revoke(self, intent: StartIntent) -> None:
        """The one revocation of an admin's start past the review rule (`StartIntent`): from here on no answer of the
        hub releases or orders anything for it, and its open start is ended for good at the next chance
        (`_start_end`). The ledger holds it as revoked already."""
        if not intent.revoked:
            self.log(f"ci.start_revoked number={intent.number} asked={intent.end or 'none'}")
        intent.end, intent.version, intent.served = PULL_LEFT, None, ()

    def _intend(self, start: Mapping[str, Any]) -> None:
        """A start of the hub's list as an intent (`StartIntent`), once; one that does not fit is left out. One the hub
        ordered itself orders the light checks alone (`ALL_LIGHT`), whatever names it carries: also an intent the ledger
        of a controller from before the list `automatic` kept with names, as long as its end was not asked. One whose
        end was asked is no longer listed; the answer to its end says whose it is (`_start_end`), as for a named start
        of a list that does not tell the two apart. Only here an admin's start past the review rule becomes live
        (`StartIntent`): when the hub lists one this controller has no note of. Every other start of ADR-4463 keeps the
        workgroup it names, whoever gave it, and is compared with the one that bears the head's run (`_start_judged`):
        the hub does not know that one for certain outside the core repositories. Only an admin's start the hub says is
        of a core repository (`outside` false) needs no comparison; without that word it is compared as well. An admin's
        start past the review rule older than what the controller saw of its head is revoked at once (`_stands`)."""
        ident, automatic, listed = start.get("id"), start.get("automatic") is True, start.get("automatic") is False
        if not isinstance(ident, str) or START_ID.fullmatch(ident) is None:
            return
        known = self.start_intents.get(ident)
        if known is not None:
            if known.unplaced:
                self._place_start(ident, known, start)
            elif automatic and known.end is None:
                known.names = (ALL_LIGHT,)
            elif listed and known.unsure:
                known.member = True
            return
        record = {"repo": start.get("repo"), "number": start.get("number"), "sha": start.get("head_sha")}
        past, rerun = start.get("past_review") is True, start.get("rerun") is True
        polled = start.get("poll_only") is True
        if past or rerun or polled:
            checks, mark = start.get("checks"), AGAIN if rerun else ""
            names = [f"{mark}{name}" for name in checks] if isinstance(checks, list) else None
            # the hub judged the workgroup of an admin's start in a core repository itself, as of every member's there
            judged = polled and not rerun and start.get("by_admin") is True and start.get("outside") is False
            scoped = {**record, "id": ident, "names": names, "wg": None if judged else start.get("wg_id")}
            again = start_intent_of({**scoped, "member": True, "past": past, "poll_only": polled, "core": judged})
            intent = None if again is None or (again[1].wg is None and not judged) else again[1]
            if intent is not None and past:
                intent.end, intent.since = None, self.clock()
                if not self._stands(start):
                    self._revoke(intent)
        else:
            found = command_of({**record, "names": [ALL_LIGHT] if automatic else start.get("checks")})
            fits = found is not None and (ALL_LIGHT in found[3]) is automatic
            intent = StartIntent(*found, member=bool(found[3]) and listed) if found is not None and fits else None
        if intent is not None:
            self._keep(ident, intent)

    def _place_start(self, ident: str, known: StartIntent, start: Mapping[str, Any]) -> None:
        """The hub lists a start of ADR-4463 that the ledger of an older controller kept without a workgroup
        (`StartIntent.unplaced`): that controller took the hub's word that an admin gave it for the hub's judgement of
        the workgroup, which holds in a core repository alone. The list says which it is. Of a core repository it stays
        as it is; else it takes the workgroup the hub names and is judged for it (`_start_judged`), also where `taken`
        was asked already: the hub lists it, so it recorded no end. Without a workgroup it is left out, as a new one."""
        wg = start.get("wg_id")
        if start.get("rerun") is not True and start.get("by_admin") is True and start.get("outside") is False:
            known.core = True
        elif isinstance(wg, str) and START_ID.fullmatch(wg) is not None:
            known.wg = wg
            if known.end == "taken":
                known.end = None  # `served` stays: a check that began for it is not ordered a second time
        else:
            del self.start_intents[ident]

    def _start_judged(self, intent: StartIntent) -> str | None:
        """The end of an intent by the definition its head is followed with (`_start_end`), None while it waits. A
        refusal is final, so a name no check holds waits while the start may be one the hub ordered itself. A start that
        names its workgroup (`StartIntent.wg`) counts only from the one that bears the head's run - of the repository
        for a release rule's head, else of the task the head is attributed to: the hub cannot tell whose a release is
        while it knows no task of it, nor always who created a pull request outside the core repositories. It waits
        while nobody bears the run yet, since no check starts then either; another workgroup's ends `OTHER_WORKGROUP`,
        and one of a head the controller refused, because no session created the pull request, `NOT_FROM_SESSION`.
        One that names no check, or a heavy one, ends `UNKNOWN_CHECK`: no order starts a heavy check, neither for the
        first time nor again (ADR-4552)."""
        if not intent.names:
            return UNKNOWN_CHECK
        head = self.heads.get((intent.repo, intent.number))
        if head is None or head.sha != intent.sha:
            refused = self.refused.get((intent.repo, intent.number)) == intent.sha
            return NOT_FROM_SESSION if refused and intent.wg is not None else None
        if intent.wg is not None:
            if head.attribution is None:
                return None
            if head.attribution.owner.wg_id != intent.wg:
                return OTHER_WORKGROUP
        if all(any(orders_check(check, {name}) for check in head.checks) for name in intent.names):
            return "taken"
        return None if intent.unsure else UNKNOWN_CHECK

    def _starts_by_order(self, head: Head, check: Check) -> bool:
        """Whether a command starts the check the head has no run of."""
        return orders_check(check, self._open_orders(head, check))

    def _open_orders(self, head: Head, check: Check) -> set[str]:
        """The orders of the head as far as they still ask for `check` (`open_names`): a run of it fulfils them while
        the head has that run (under another definition of the base it has none, so every order counts)."""
        return open_names(check.name, head.orders) if self._known_run(head, check.name) else head.orders

    def _known_run(self, head: Head, name: str) -> bool:
        """Whether the check has or had a run on the head under its definition: one of this start of the controller, or
        one the ledger kept of an earlier start, ended (`ended_runs`) or still open (`orphans`)."""
        key = (head.repository.key, head.number, head.sha, head.version)
        return (
            any(run.check.name == name for run in head.runs)
            or (*key, name) in self.ended_runs
            or any(
                (orphan.repo.lower(), orphan.number, orphan.sha, orphan.version) == key and name in dict(orphan.checks)
                for orphan in self.orphans
            )
        )

    async def _start_end(self, ident: str, intent: StartIntent, pulls: Sequence[Pull]) -> None:
        """Settle one intent (step 2b of the module docstring). While its head is not followed under the base's
        definition, it waits (`_pull` follows such a head, as for a pending command; the hub's expiry bounds the wait).
        Then its names are judged with the definition the controller follows that head with and the comment command's
        rule (`orders_check`, `Head.checks`): a name no check holds - or a start of the hub's own under a definition
        without a light check - ends it `refused` `unknown_check`, else `taken`. While nothing says whether a named
        start is a member's (`StartIntent.unsure`), such a name refuses nothing, because the hub's own start runs the
        light checks whatever they are called by now: the intent waits for a list that tells the two apart, or until
        the hub no longer lists it. The
        end is written into the intent and the ledger before it is asked, so a restart asks the same end again. Only an
        end the hub confirmed counts: a confirmed `taken` - also the hub's answer to the repeat of this device's own
        end, after a lost answer - becomes a pending command exactly as a comment's, from
        where it starts like a comment (`_take_orders`, `_grow`), but only while this poll's list of the open pull
        requests (`pulls`) names the pull request with exactly the start's head - followed yet or not, also a draft
        without the label `ci`, as for a comment's command. Else it is dropped (`not_the_head`, or `not_open` when the
        list does not name the pull request), so it never replaces the pending command of a newer head: a pending
        command it joins is of the same head (`_add_pending`), any other is of an older one. The hub's answer also says
        with `automatic` whether it ordered the start itself: then the start orders the light checks alone, whatever
        names an older controller saved. While the answer does not say so (an older hub or runner), a start nothing else
        tells apart (`StartIntent.unsure`) starts nothing and its end is asked again. A confirmed refusal, or a
        refusal of the hub (another controller ended it, it expired, its head was pushed over, its pull request closed),
        drops the intent; an unknown outcome keeps it, and the end is asked again on the next poll. An end the ledger
        does not take is not asked at all, so an admin's start past the review rule is taken only once the ledger holds
        its note. A confirmed `PULL_LEFT` closes a revoked one (`StartIntent`). A start of ADR-4463 is asked for only
        once the poll follows the head by itself (`_start_lacks`)."""
        if intent.end is None:
            end = self._start_judged(intent)
            lacks = self._start_lacks(intent, end)
            if lacks is not None:
                await self._start_blocked(ident, intent, lacks)
            if end is None or lacks is not None:
                return
            head = self.heads.get((intent.repo, intent.number))
            intent.end = end
            if intent.past and end == "taken" and head is not None:
                intent.version = head.version
            if not self._save_ledger():
                intent.end = intent.version = None  # nothing was asked: judged again on the next poll
                return
        outcome, reason = ("taken", None) if intent.end == "taken" else ("refused", intent.end)
        answer = await self._start_told(ident, intent, outcome, reason)
        if answer is None:
            return
        current = next((pull.head_sha for pull in pulls if pull.number == intent.number), None)
        ordered = answer.get("automatic")
        if ordered is True:
            intent.names = (ALL_LIGHT,)
        elif ordered is None and reason is None and current == intent.sha and intent.unsure:
            return  # whose start it is, only a later answer says
        del self.start_intents[ident]
        if reason is not None:
            self.log(f"ci.start_ended number={intent.number} reason={reason}")
            return
        if current != intent.sha or intent.unplaced:
            # pushed over or closed since the end was asked (a lost answer, then a push): the hub reads it
            # `not_the_head` or `not_open`, and a pending command of the newer head - a comment's - stays as it is.
            # Or an older controller asked `taken` without the workgroup, and the hub no longer lists the start: nothing
            # says for whom it may run, so it starts nothing; a new start runs the check
            dropped = "not_open" if current is None else "not_the_head"
            dropped = dropped if current != intent.sha else "workgroup_unknown"
            self.log(f"ci.start_dropped number={intent.number} reason={dropped}")
            return
        if intent.past and intent.wg is not None and intent.version is not None:
            self._pass_over((intent.repo, intent.number), intent, intent.wg, intent.version)
        self._bear((intent.repo, intent.number), intent.sha, intent.names, intent.wg)
        key, served = (intent.repo, intent.number), intent.served
        self._add_pending(key, intent.sha, intent.names, served, poll_only=intent.poll_only)
        named = "light" if ALL_LIGHT in intent.names else len(intent.names)
        what = "rerun" if any(name.startswith(AGAIN) for name in intent.names) else "start"
        self.log(f"ci.{what} number={intent.number} checks={named}")

    def _start_lacks(self, intent: StartIntent, end: str | None) -> str | None:
        """What a start of ADR-4463 judged `end` waits for of the poll (`WAITING`), None when the poll follows its head.
        Such a start causes no read of facts at GitHub (KONZEPT E-93), so its head is not followed for it: it waits, and
        the hub shows for what (`_start_blocked`). On a followed head it goes on like every other start."""
        if not intent.poll_only:
            return None
        key = (intent.repo, intent.number)
        head = self.heads.get(key)
        if head is None or head.sha != intent.sha:
            return HEAD_NOT_SYNCED if end is None and self.unfollowed.get(key) == intent.sha else None
        return None

    async def _start_blocked(self, ident: str, intent: StartIntent, lacks: str) -> None:
        """Tell the hub once what the start waits for; it stays open there. One the hub did not take is told again on
        the next poll."""
        self.told = {known: said for known, said in self.told.items() if known in self.start_intents}
        if self.told.get(ident) == lacks:
            return
        try:
            await self._call("start_end", start_id=ident, outcome="refused", reason=lacks)
        except LinkDown:
            return
        except LinkRefused as refused:
            if refused.code not in ("ended", "not_found", "request_invalid"):
                return
        self.told[ident] = lacks
        self.log(f"ci.start_waits number={intent.number} reason={lacks}")

    async def _start_told(
        self, ident: str, intent: StartIntent, outcome: str, reason: str | None
    ) -> Mapping[str, Any] | None:
        """The hub's answer to the end of the start (`_start_end`), None without one: the end is asked again on the next
        poll, unless the hub's refusal is its last word. Of an admin's start past the review rule only `ended` to a
        revoked one is: to any other end the hub refuses also a start it still keeps open, because its own records do
        not show the head just now, and would list it again later. So that refusal revokes it, and one the hub does not
        find or does not understand stays revoked until `BYPASS_KEEP_S`."""
        try:
            return await self._call("start_end", start_id=ident, outcome=outcome, reason=reason)
        except LinkRefused as refused:
            self.log(f"ci.start_refused number={intent.number} outcome={outcome} code={refused.code}")
            if refused.code == "request_invalid" and intent.end in (OTHER_WORKGROUP, NOT_FROM_SESSION):
                intent.end = UNKNOWN_CHECK  # a hub or runner from before these: the one it knows ends the start as well
            elif refused.code in ("ended", "not_found", "request_invalid"):
                if intent.past and not (intent.revoked and refused.code == "ended"):
                    self._revoke(intent)
                else:
                    del self.start_intents[ident]  # the hub's last word, or a request no hub ever took
        except LinkDown:
            pass
        return None

    def _bear(self, key: tuple[str, int], sha: str, names: Sequence[str], wg: str | None) -> None:
        """Keep for each check an accepted order of the head names the workgroup it named
        (`bearers`); None for an order that names none - a comment, or a start whose workgroup the hub knew itself -
        which lifts what an earlier start of the same check named and is not kept otherwise."""
        known, kept = self.bearers.pop(key, ("", {}))
        named = dict(kept) if known == sha else {}
        if wg is None and not named:
            return
        for name in names:
            order = name.removeprefix(AGAIN)
            named.pop(order, None)  # the newest order stands last
            named[order] = wg
        self.bearers[key] = (sha, named)

    def _bearer_changed(self, head: Head, check: Check) -> bool:
        """The newest order of exactly this check named another workgroup than the one that bears the run now
        (`bearers`): the head was attributed anew since, for example after a restart. What a start ordered never goes to
        the account of a workgroup nobody asked for; a new start of the check by the one that bears the run releases
        it, a start of another check does not."""
        sha, named = self.bearers.get((head.repository.key, head.number), ("", {}))
        if sha != head.sha or head.attribution is None:
            return False
        orders = (check.name, ALL_LIGHT)
        wg = next((wg for order, wg in reversed(named.items()) if order in orders), None)
        return wg is not None and wg != head.attribution.owner.wg_id

    def _named_nobody(self, head: Head, check: Check) -> bool:
        """The newest order of exactly this check is one an older controller kept without a workgroup (`NOBODY`,
        `_bear_nobody`): it starts for no workgroup, whoever bears the run and also while nobody is known to yet."""
        sha, named = self.bearers.get((head.repository.key, head.number), ("", {}))
        orders = (check.name, ALL_LIGHT)
        wg = next((wg for order, wg in reversed(named.items()) if order in orders), None)
        return sha == head.sha and wg == NOBODY

    def _pass_over(self, key: tuple[str, int], intent: StartIntent, wg: str, version: str) -> None:
        """An admin's start past the review rule the hub confirmed taken: the checks it orders join those released for
        the same head, workgroup and definition (`Exemption`); one of another is replaced. A check that began since the
        end was asked (`StartIntent.served`) needs none any more."""
        found = self.past_review.pop(key, None)
        if found is None or (found.sha, found.wg, found.version) != (intent.sha, wg, version):
            found = Exemption(intent.sha, wg, version, set())
        found.given |= set(intent.names) - set(intent.served)
        self.past_review[key] = found
        self.cut.pop(key, None)
        while len(self.past_review) > ORDERS_SEEN_MAX:
            del self.past_review[next(iter(self.past_review))]
        self.log(f"ci.review_passed_over number={intent.number} sha={intent.sha[:12]} checks={len(intent.names)}")

    def _say_cut(self, head: Head, run: Run) -> None:
        """The check comes back after a restart that ended the release it waited with (`cut`): its status says so, once
        per check."""
        sha, names = self.cut.get((head.repository.key, head.number), ("", set[str]()))
        if sha == head.sha and run.check.name in names:
            run.unreleased = RESTARTED
            names.remove(run.check.name)

    def _exempt(self, head: Head) -> Exemption | None:
        """What an admin's starts released of exactly this head under its definition for the workgroup that bears its
        run now, None without; one of another head, definition or bearer is dropped, since its start counts there alone.
        `given` holds only while the start's order waits (`pending`), so no later order finds it."""
        key, bearer = (head.repository.key, head.number), head.attribution
        found = self.past_review.get(key)
        if found is None or bearer is None:
            return None  # nobody bears the run yet: no check starts either
        if (found.sha, found.version, found.wg) != (head.sha, head.version, bearer.owner.wg_id):
            del self.past_review[key]
            return None
        if head.checks:
            sha, orders = self.pending.get(key, ("", set[str]()))
            # an order a run fulfilled already (`SERVED`) waits for nothing
            waiting = {
                check.name
                for check in head.checks
                if sha == head.sha and orders_check(check, open_names(check.name, orders))
            }
            found.given &= waiting
        return found

    def _pass(self, head: Head) -> None:
        """Name on the head the checks its hold does not hold (`Head.passed`, `_exempt`): those whose order waits, and
        those whose run is the released one."""
        found = self._exempt(head)
        if found is None:
            head.passed = frozenset()
            return
        head.passed = frozenset(found.given | {run.check.name for run in head.runs if found.releases(run)})

    def _drop_release(self, head: Head, name: str) -> None:
        """What an admin's start released of the check's key so far ends (`Exemption.drop`)."""
        found = self._exempt(head)
        if found is not None:
            found.drop(name)
            if not (found.given or found.runs or found.sent):
                del self.past_review[(head.repository.key, head.number)]

    def _spend(self, head: Head, run: Run) -> bool:
        """Whether the check may go to the runner now (`_start`), after its key is final: the head has its Review 1, or
        an admin's start releases exactly this key. A release is spent here, before the start it allows
        (`Exemption`): the ledger names the key as sent and the run as `unsure`, so nothing starts under it again, also
        after a restart (`_ask_spent`). While the ledger cannot be written nothing starts and the release waits."""
        found, name = self._exempt(head), run.check.name
        if found is None or not found.releases(run):
            return head.reviewed
        if head.reviewed:  # its Review 1 came: it starts by that, and what was released of it is over
            found.given.discard(name)
            self._drop_release(head, name)
            return True
        before = set(found.given), dict(found.runs), dict(found.sent), run.unsure
        found.given.discard(name)
        found.drop(name)
        found.sent[name] = run.attempt
        run.unsure = True
        if self._save_ledger():
            return True
        found.given, found.runs, found.sent, run.unsure = before
        self._wait(run, WAIT_LEDGER, "the CI controller cannot write its ledger")
        return False

    def _unspend(self, head: Head, run: Run) -> bool:
        """The runner's socket could not be opened, so the start `_spend` allowed never left: the release waits again
        (True). A crash before the next ledger loses it, which starts nothing."""
        found, name = self._exempt(head), run.check.name
        if found is None or not found.asked(run):
            return False
        found.runs[name] = found.sent.pop(name)
        return True

    async def _ask_spent(self, head: Head, run: Run) -> None:
        """The release of this key was spent and the answer to its start is missing: ask the runner whether a check runs
        or ran under the key (`joined`) and take that one. A release allows one execution, so no `check` is sent again:
        the runner may have forgotten a check that ran (`area.KEEP_S`, its restart). One it does not know - or an older
        runner that cannot say - ends `error` `runner_restarted` as every check a restart cut: the hub's schedule may
        queue it again, held for the Review 1, and an admin may start it anew."""
        try:
            answer = await self._call("joined", key=self._key(head, run))
        except (LinkDown, LinkRefused) as error:
            if not isinstance(error, LinkRefused) or error.code != "unknown_op":
                self._wait(run, WAIT_RUNNER, runner_text("check", error))
                return
            answer = {}
        if isinstance(answer.get("check_id"), str):
            self._began(head, run, answer)
            return
        self.log(f"ci.release_lost number={head.number} check={run.check.name}")
        run.unsure = False
        self._drop_release(head, run.check.name)
        await self._ended(head, run, {"state": "error", "reason": RUNNER_RESTARTED})

    @staticmethod
    def _key(head: Head, run: Run) -> str:
        """The check's key in the runner."""
        return f"{head.repository.key}#{head.number}@{head.sha}/{head.version}/{run.check.name}{run.suffix}"

    def _bind_release(self, head: Head, run: Run) -> None:
        """The queued run is about to fulfil the pending orders of its check, and its key is final (`_fulfilled`): what
        an admin's start released for these orders goes to this run now. `Exemption.given` holds a release only while
        its order waits, so once the order is marked `SERVED` the release would be lost, and the check held for good
        although the hub shows the start as taken."""
        found, name = self._exempt(head), run.check.name
        if found is not None and name in found.given:
            found.given.discard(name)
            found.runs[name] = run.attempt

    def _apply_exempt(self, head: Head) -> None:
        """The pending orders of the head were applied (`_handled`, before they go): the release of each check belongs
        to the queued run the head has of it now (`Exemption.runs`), except one whose order stays pending because the
        runner did not answer (`Head.unanswered`). A check that runs or ended without a reason to run again needs none
        any more. What names a key the head no longer has is over."""
        found = self._exempt(head)
        if found is None or not head.checks:
            return
        queued = {run.check.name: run for run in head.runs if run.state == "queued"}
        waiting = {run.check.name for run in head.runs if orders_check(run.check, head.unanswered)}
        found.runs.update({name: queued[name].attempt for name in (found.given - waiting) & set(queued)})
        found.given &= waiting
        found.runs = {name: at for name, at in found.runs.items() if name in queued and queued[name].attempt == at}
        found.sent = {name: at for name, at in found.sent.items() if name in queued and found.asked(queued[name])}
        if not (found.given or found.runs or found.sent):
            del self.past_review[(head.repository.key, head.number)]

    def _start_waits(self, key: tuple[str, int], sha: str) -> bool:
        """A hub's start of exactly this head waits for the head to be followed (`_start_end`): `_pull` follows it then
        also as a draft without the label `ci`, as it does for a pending command, which starts nothing by itself. Never
        for a start of ADR-4463 (`_start_lacks`)."""
        return any(
            (intent.repo, intent.number, intent.sha) == (*key, sha) and intent.end is None and not intent.poll_only
            for intent in self.start_intents.values()
        )

    def _take_orders(self, key: tuple[str, int], head: Head) -> None:
        """Copy a pending manual command of `head` into `head.orders`; it stays pending (and in the ledger) until
        `_grow` added its checks (`_followed`)."""
        pending = self.pending.get(key)
        if pending is not None and pending[0] == head.sha:
            head.orders = set(pending[1])  # as it is now: orders kept from a failed poll may be fulfilled meanwhile

    def _handled(self, key: tuple[str, int], head: Head) -> None:
        """The pending command of the head is applied; what it asked of a check whose state the runner did not answer
        (`Head.unanswered`) stays pending, so the next poll asks again and no start is lost. What an admin's start
        released is bound to the runs the head has now (`_apply_exempt`)."""
        self._apply_exempt(head)
        self.pending.pop(key, None)
        if head.unanswered:
            self.pending[key] = (head.sha, set(head.unanswered))
            head.unanswered.clear()

    def _fulfilled(self, head: Head, run: Run, *, begins: bool = True) -> None:
        """A run of the check begins - the hub's schedule queued it again (`_again`), or a queued one starts (`_start`):
        it is the one the pending orders of the check waited for, so they never add another one after it (`SERVED`). The
        orders stay until the next poll, which still applies them when the base's definition changed meanwhile. The
        run takes no key whose end the runner may keep where the orders ask for a new one (`_renew_key`), and takes over
        what an admin's start released for them (`_bind_release`). The same holds
        for a hub's start whose `taken` the hub has not confirmed yet (`StartIntent.served`), but that one never changes
        the key, since another controller may have taken it: where the run may join an end the start runs again, it
        fulfils nothing, and the start counts once it is confirmed. An admin's start past the review rule is not
        fulfilled by a run that only waits (`begins` false, `_again`): that run may be held for the Review 1 the start
        passes over, and is released once the start is confirmed."""
        name = run.check.name
        sha, names = self.pending.get((head.repository.key, head.number), ("", set()))
        if sha == head.sha and orders_check(run.check, names):
            self._order_run(head, run, names)
            if SERVED + name not in names:
                self._renew_key(head, run, open_names(name, names))
                self._bind_release(head, run)  # before the mark, which ends what waits for the order
                names.add(SERVED + name)
        for intent in self._taken_starts(head):
            if intent.past and not begins:
                continue
            orders = set(intent.names)
            fulfils = orders_check(run.check, orders) and not self._joins_end(head, run, orders)
            if fulfils and name not in intent.served:
                intent.served = (*intent.served, name)

    def _unfulfilled(self, head: Head, run: Run) -> None:
        """The runner refused the start of the check, so no run began: what `_fulfilled` marked is open again."""
        name = run.check.name
        sha, names = self.pending.get((head.repository.key, head.number), ("", set()))
        if sha == head.sha:
            names.discard(SERVED + name)
        for intent in self._taken_starts(head):
            intent.served = tuple(other for other in intent.served if other != name)

    def _taken_starts(self, head: Head) -> list[StartIntent]:
        """The hub's starts of exactly this head whose end `taken` was asked and not confirmed yet."""
        key = (head.repository.key, head.number, head.sha)
        return [
            intent
            for intent in self.start_intents.values()
            if intent.end == "taken" and (intent.repo, intent.number, intent.sha) == key
        ]

    async def _end_head(self, head: Head, reason: str, note: str = NEWER_HEAD) -> None:
        """Cancel the checks of a head that is no longer the head of an open pull request, or whose base changed its
        definition; a superseded head's open checks, and its aggregate while one was open, become `error` with `note`
        ("superseded by a newer head" or by a changed definition of the base). A superseded head whose checks had all
        ended gets its final aggregate when GitHub had not taken it yet; one whose checks all passed but whose light
        checks never ran (`unstarted`) had no final aggregate - it is `pending` - so it gets `error` with `note` as
        well, while a `failure` or `error` of its ended checks stays its final word. Each of these statuses carries the
        head's digest (`definition.stamped`). A check whose `error` end waits for the hub's retry decision
        (`Run.awaiting`) had ended and was audited already: nothing is cancelled, the decision is dropped (the schedule
        no longer applies to a head that is not checked any more), and its status is that of an open check. An ended
        check of a superseded head keeps its final status, posted now when GitHub had not taken it. A status
        GitHub refuses here is posted again on later ticks (`_last_word`). The keys its runs used are remembered for the
        case that the head or the definition comes back (`left_runs`)."""
        repository = head.repository
        if reason == "superseded":
            self._enter(head)  # while its checks are open in the ledger; each last word asks again (`_flush`)
        self._end_releases(head)
        for run in head.runs:
            if run.state != "queued" or run.attempt or run.unsure:  # else the runner knows no key of the check
                left = (repository.key, head.number, head.sha, head.version, run.check.name)
                self._leave_run(left, run.attempt, run.state)
        superseded = reason == "superseded" and (not head.done or head.summary()[0] == "pending")
        last = ("error", note) if superseded else head.summary()
        rests = NEW if superseded else head.basis(last[0])
        for run in head.runs:
            waited, run.awaiting = run.awaiting is not None, None
            if run.state in FINAL and not waited:
                order = self._order(head, run)
                word = run.want if run.want != run.posted else None  # the one GitHub had not taken
                if reason == "superseded" and word is not None and head.says(run):
                    basis = SAVED if run.saved else NEW
                    await self._last_word(head, run.check.context, word, order=order, note=note, basis=basis)
                continue
            if not waited:
                if run.check_id is not None:
                    await self._cancel(run.check_id, reason)  # sent again until the runner takes it (`cancels`)
                run.state, run.reason = "cancelled", reason
                self.metrics.ended["cancelled"] += 1
            if superseded and head.says(run):
                await self._last_word(head, run.check.context, ("error", note))
            await self._audit_end(head, run, duration_ms=None, workvm_id=None)  # once: an ended run is audited already
        if reason == "superseded" and head.sums and last != head.summary_posted:
            # the last aggregate GitHub took may still be pending (its final post was refused): post the head's
            # last word, again on later ticks until GitHub takes it
            await self._last_word(head, aggregate.CONTEXT, last, basis=rests)
        if not await self._report(head):
            self.ending.append((head, self.clock()))  # its last reports are asked again (`advance`)
        self._drop_archive(head)
        self.log(f"ci.head_ended number={head.number} reason={reason}")

    def _end_releases(self, head: Head) -> None:
        """The head comes back without what an admin's starts released of it, also under a changed definition, which may
        change back before the hub answers a start whose end was asked."""
        key = (head.repository.key, head.number)
        released = self.past_review.get(key)
        if released is not None and released.sha == head.sha:
            del self.past_review[key]
        for intent in self._taken_starts(head):
            if intent.past:
                self._revoke(intent)

    async def _definition(self, repository: Repository, ref: str) -> tuple[bool, bytes | None]:
        """`(read, file)`: `.agent/ci.json` on `ref`; a failed read is `(False, None)`, counted and asked again."""
        try:
            return True, await self.github.definition(repository, ref)
        except GitHubUnavailable as error:
            self.metrics.github["definition"] += 1
            self.log(f"ci.github_failed call=definition error={error.kind}")
            return False, None

    async def _ask_missed(self) -> None:
        """Take the pull requests again whose Review 1 or owner the runner did not answer for (`missed`), so a runner
        that was slow once costs a head seconds and not a poll. The Review 1 of the first `MISSED_AT_ONCE` is asked for
        at once (`foreseen`), so the round waits once for all of them, and drafts without a Review 1 keep no reviewed
        head waiting. The first whose owner gets no answer again ends the round. So does the end of `TICK_S`, since the
        checks are neither started nor followed meanwhile. Who got no answer goes behind the others, so every pull
        request has its turn."""
        began = self.clock()
        waiting = list(self.missed.items())[:MISSED_AT_ONCE]
        drafts = {key: found for key, found in waiting if not light_allowed(found[1])}
        self.asking_missed = True
        try:
            answers = await asyncio.gather(*(self._review1_recorded(*found) for found in drafts.values()))
            self.foreseen = dict(zip(drafts, answers, strict=True))
            for key, (repository, pull) in waiting:
                unread = key in self.foreseen and self.foreseen[key] is None
                await self._pull(repository, pull)
                self._note_unfollowed(repository, pull)
                if (key in self.missed and not unread) or self.clock() - began >= TICK_S:
                    return
        finally:
            self.asking_missed, self.foreseen = False, {}

    async def _pull(self, repository: Repository, pull: Pull) -> None:
        key = (repository.key, pull.number)
        self.missed.pop(key, None)
        await self._supersede(repository, pull)  # `poll` did it already; a head followed now is the pull's head
        pending = self.pending.get(key)
        if pending is not None and pending[0] != pull.head_sha:
            del self.pending[key]  # a command names exactly one head: a newer head drops it
            pending = None
        if key in self.bearers and self.bearers[key][0] != pull.head_sha:
            del self.bearers[key]
        if key in self.poll_only and self.poll_only[key].sha != pull.head_sha:
            del self.poll_only[key]
        if await self._followed(repository, pull, key) or self.refused.get(key) == pull.head_sha:
            return
        allowed = light_allowed(pull) or await self._recorded(repository, pull)
        ordered = pending is not None and self._others_wait(key, pull.head_sha, pending[1])
        if not ordered and not allowed and not self._start_waits(key, pull.head_sha):
            version = await self._waiting_version(repository, pull)
            if not self._orphaned(repository, pull, version):
                await self._judge_left(repository, pull)
                return  # ADR-889 rule 1: such a draft starts nothing - no attribution, status or VM
        release = release_attribution(repository, pull.number, pull.head_ref, pull.base_ref, pull.same_repository)
        if release is not None:
            await self._accept(repository, pull, release)
            return
        try:
            decision = await attribute(repository.repo, pull.number, self.config, self.pulls, pull.pull_id)
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.attribution_failed number={pull.number} error={type(error).__name__}")
            self.missed[key] = (repository, pull)
            return  # asked again on the next tick
        if isinstance(decision, Refusal) and self._link_may_come(pull, decision):
            if key not in self.unattributed:
                self.unattributed.add(key)
                self.log(f"ci.head_unattributed number={pull.number} wait_s={int(LINK_WAIT_S)}")
            return  # asked again on the next poll: the creating device may not have registered its link yet
        self.unattributed.discard(key)
        if isinstance(decision, Refusal):
            self.refused[key] = pull.head_sha
            # a waiting retry decision of the head can never be restored now: it ends as `_settle` ends such an orphan
            self._end_waiting(repository, pull.number, pull.head_sha, NOT_CHECKED)
            self.metrics.refused[decision.reason] += 1
            self.log(f"ci.head_refused number={pull.number} reason={decision.reason}")
            await self._audit(
                repository.task_id,
                (repository, pull.number, pull.head_sha),
                "refused",
                result="denied",
                reason=decision.reason,
            )
            return
        await self._accept(repository, pull, decision, light=allowed)

    def _note_unfollowed(self, repository: Repository, pull: Pull) -> None:
        """Keep whether this poll follows the pull request's head (`unfollowed`)."""
        key = (repository.key, pull.number)
        if key in self.heads or self.refused.get(key) == pull.head_sha:
            self.unfollowed.pop(key, None)
        else:
            self.unfollowed[key] = pull.head_sha

    async def _recorded(self, repository: Repository, pull: Pull) -> bool:
        """The light checks of a draft without the label `ci` may start: the hub answers that the review records decide
        and that exactly this head has a clean Review 1 record (the runner's `review`, no read at GitHub). There the
        record is the start of the light checks, the label is no condition and nobody sets it, and the draft leaves
        draft only once these checks passed. Never a release rule's pull request, which starts without a Review 1. Asked
        once per poll until the head is followed for it (`Head.recorded`); every other answer is False, and the next
        poll asks again. No answer, or one whose read of the hub failed, is False as well, and the next tick asks again
        (`missed`)."""
        if repository.release(pull.head_ref, pull.base_ref, pull.same_repository):
            return False
        head = self.heads.get((repository.key, pull.number))
        if head is not None and head.sha == pull.head_sha and head.recorded:
            return True
        key = (repository.key, pull.number)
        found = self.foreseen[key] if key in self.foreseen else await self._review1_recorded(repository, pull)
        if found is None:
            self.missed[key] = (repository, pull)
        return found is True

    async def _review1_recorded(self, repository: Repository, pull: Pull) -> bool | None:
        """The runner's answer to `review` for `_recorded`; None without one, or when its read of the hub failed."""
        try:
            answer = await self._call("review", repo=repository.repo, sha=pull.head_sha, number=pull.number)
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.review_unknown number={pull.number} error={type(error).__name__}")
            # an older runner never answers it
            return False if isinstance(error, LinkRefused) and error.code == "unknown_op" else None
        if answer.get("unread") is not None:
            return None
        return answer.get("records") is True and answer.get("first") is True

    def _orphaned(self, repository: Repository, pull: Pull, version: str | None) -> bool:
        """The ledger names open checks of exactly the pull request's head that need this start (`orphans`,
        `Orphan.live`: a started check, or one a command ordered): the head is followed again, also on a draft without
        the label `ci`, so it takes those checks over in `_grow` (`_adopt`, `_resume`) instead of keeping them
        `pending`. An orphan with
        paused light checks only gives no reason to attribute such a draft or fetch its archive (ADR-889 rule 1); it
        stays in the ledger with its `attempts` until the label, ready for review or a command attributes the head. An
        `error` end of the head whose retry decision still waits needs this start as well, but only one of the base's
        current definition (`version`, `_waiting_version`), which `_new_run` restores (`_waits`). A check queued for a
        start of ADR-4463 alone (`PollOnly.runs`) gives no reason either, nor does the order of such a start alone
        (`PollOnly.ordered`) for a check that has not started: it stays in the ledger until the regular poll follows the
        head. The waiting retry decision of such a check is decided without the head (`_judge_left`)."""
        marks = self.poll_only.get((repository.key, pull.number))
        if marks is None or marks.sha != pull.head_sha:
            marks = PollOnly(pull.head_sha)
        return any(
            (orphan.repo.lower(), orphan.number, orphan.sha) == (repository.key, pull.number, pull.head_sha)
            and replace(
                orphan,
                checks=tuple(check for check in orphan.checks if check[0] not in marks.runs),
                ordered=tuple(name for name in orphan.ordered if name not in marks.ordered),
            ).live
            for orphan in self.orphans
        ) or (version is not None and self._waits(repository, pull.number, pull.head_sha, version))

    async def _followed(self, repository: Repository, pull: Pull, key: tuple[str, int]) -> bool:
        """True while the controller follows the pull request's current head under the base's current definition: its
        light checks may start now (`Head.light`), a pending manual command is taken, and `_grow` adds what may run. The
        head followed here is the pull request's current head (`_supersede` ended an older one); a head whose base
        changed the definition ends at once (`superseded`): False, so the pull request is decided anew."""
        head = self.heads.get(key)
        if head is None:
            return False
        read, raw = await self._definition(repository, pull.base_ref)
        if not read or raw == head.definition:
            head.light = light_allowed(pull)
            # kept for the head once true: a runner that does not answer never stops a check that runs, and a queued one
            # starts only while the records decide (`Head.paused`)
            head.recorded = not head.light and await self._recorded(repository, pull)
            head.light = head.light or head.recorded
            await self._pause(head)
            self._take_orders(key, head)
            if await self._grow(head):
                self._handled(key, head)
            return True
        await self._end_head(head, "superseded", NEW_DEFINITION)
        del self.heads[key]
        return False

    async def _pause(self, head: Head) -> None:
        """ADR-889 rule 1 for a pull request that became a draft without the label `ci` again: a light check of it that
        no command ordered keeps no VM. A started one is cancelled in the runner (`stopped`, sent again until the runner
        takes it) and queued again, paused (`Head.paused`); its next start carries a new key (`Run.attempt`), so the
        runner never joins the stopped check. The label `ci` or ready for review starts it again. The stopped attempt is
        audited `ended` (`cancelled`, `stopped`) like every check that ends, and the next attempt counts its wait from
        now (`Run.queued_at`, the pickup time and the room wait of ADR-817). A check whose `error` end waits for the
        hub's retry decision (`Run.awaiting`) ended and was audited already: it is left as it is - `_judge` decides, and
        a retry it queues waits paused like every queued light check of such a draft (Review 2 of #1061)."""
        if head.light:
            return
        for run in head.runs:
            if run.ordered or run.state != "running" or run.check_id is None:
                continue
            await self._cancel(run.check_id, "stopped")
            run.state, run.reason = "cancelled", "stopped"
            await self._audit_end(head, run, duration_ms=None, workvm_id=None)
            self.log(f"ci.check_paused number={head.number} check={run.check.name} check_id={run.check_id}")
            run.check_id, run.started_at, run.state, run.reason, run.ready = None, None, "queued", None, False
            run.audited = False  # the next attempt is audited when it ends
            run.queued_at = self.clock()
            self._next_key(head, run)
            run.want = ("pending", PAUSED)

    def _link_may_come(self, pull: Pull, refusal: Refusal) -> bool:
        """A pull request without an owner yet that is younger than `LINK_WAIT_S`: the device that created it registers
        its hub link asynchronously (`contexts.prlinks`, retried with backoff), so "no link" is not final yet."""
        if refusal.reason != "pull_request_not_from_agent" or pull.created_at is None:
            return False
        return self.wall() - pull.created_at < LINK_WAIT_S

    def _store(self, head: Head) -> None:
        """Follow `head`; one that comes back, or whose base changed the definition, is followed anew. A last word of
        its earlier turn (a leftover) goes with the first status the head posts on the same context (`_overtake`)."""
        self.heads[(head.repository.key, head.number)] = head

    def _overtake(self, head: Head, context: str, state: str) -> None:
        """Drop the leftovers of the head's commit on `context`, on which the head posts a status now (`_status`): an
        old last word never follows a newer status. One of a context on which nothing new is posted stays until GitHub
        takes it, else that status would stay `pending` or lose its `failure`: a check the definition no longer names, a
        check of a draft without the label `ci`, the aggregate of a head without checks, and the last word of another
        pull request on the same commit while this head's status is unchanged. A `success` of another pull request that
        is newer than the check's status posted now and than every `failure` and `error` there (`fallen`) waits on:
        dropped, it would be lost, and the check could stay `pending`."""
        posted = (head.repository.key, head.sha, context)
        orders = [run.order for run in head.runs if run.check.context == context]
        self.leftovers = [
            item
            for item in self.leftovers
            if item.place != posted
            or (
                item.state == "success"
                and item.number != head.number
                and self._fell(posted) < item.order
                and any(order < item.order for order in orders)
            )
        ]

    async def _accept(
        self, repository: Repository, pull: Pull, attribution: Attribution, *, light: bool | None = None
    ) -> None:
        """Follow the head; `light`: its light checks may start (`light_allowed` or `_recorded`; None: as
        `light_allowed` says, for a release rule's head)."""
        read, raw = await self._definition(repository, pull.base_ref)
        if not read:
            return
        # a release rule's head is not held for a Review 1 comment (`attribution.release_attribution`)
        head = Head(
            repository,
            pull.number,
            pull.head_sha,
            attribution,
            definition=raw,
            reviewed=attribution.release,
            base_ref=pull.base_ref,
            priority=priority_of(pull, attribution.release),
            reviewed_at=self.clock() if attribution.release else None,
            reviewed_by=BY_RELEASE if attribution.release else None,
            accepted_at=self.clock(),
            light=light_allowed(pull) if light is None else light,
            recorded=light is True and not light_allowed(pull),
        )
        if raw is None:
            self._store(head)  # nothing to check
            self.log(f"ci.head_without_checks number={pull.number}")
            return
        try:
            checks = parse(raw)
            for notice in deprecated(checks):
                # ADR-1085 D10, ADR-1849: a former size name or time limit is read, visibly
                self.log(f"ci.definition_deprecated number={pull.number} notice={notice}")
        except DefinitionError as error:
            self.metrics.invalid += 1
            head.invalid = True
            head.extra.append((DEFINITION_CONTEXT, "error", stamped(head.version, str(error))))
            self._store(head)
            code = "" if error.code is None else f" code={error.code}"
            self.log(f"ci.definition_invalid number={pull.number} pointer={error.pointer or '/'}{code}")
            await self._post(head)
            return
        # ADR-4552: a heavy check never runs in the CI, whatever asks for it - the one place that keeps it out
        head.checks = tuple(check for check in checks if not check.heavy)
        await self._end_heavy(head)
        key = (repository.key, pull.number)
        pending = self.pending.get(key)
        if pending is not None and pending[0] == head.sha:
            head.orders |= pending[1]
        if not await self._grow(head):
            return  # the archive failed: the head is accepted again on the next poll, its command still pending
        self._handled(key, head)
        self._store(head)
        if not head.runs:
            heavy = len(checks) - len(head.checks)
            self.log(f"ci.head_without_started_checks number={pull.number} heavy={heavy} light={int(head.light)}")

    async def _grow(self, head: Head) -> bool:
        """`_grow_runs`, after the head took over what the ledger holds for exactly it (`_adopt`), so no run can start
        before its started check, its order or its stop count are back - whatever the order of polls and ticks (a tick
        runs between the pull requests of a poll, `_between`). The orphan leaves `orphans` once the runs are added."""
        orphan = self._adopt(head)
        grown = await self._grow_runs(head)
        if grown and orphan is not None:
            self.orphans = [item for item in self.orphans if item is not orphan]
            if await self._accepted(head, len(head.runs)):  # its runs came from the ledger alone
                await self._post(head)
        return grown

    def _adopt(self, head: Head) -> Orphan | None:
        """The orphan of exactly this head under the same definition (repository, number, head, digest), handed to the
        head (`_resume`) before any run is created: a stopped light check then starts under its new key
        (`Run.attempt`), a started check is followed instead of started again (Review 1 of #900)."""
        for orphan in self.orphans:
            same = (orphan.repo.lower(), orphan.number, orphan.sha) == (head.repository.key, head.number, head.sha)
            if same and orphan.version == head.version:
                self._resume(head, orphan)
                return orphan
        return None

    async def _grow_runs(self, head: Head) -> bool:
        """Queue what the head may run now (ADR-889): its light checks while its pull request is not a draft or carries
        the label `ci` (`Head.light`) and those a person's manual command ordered (`Head.orders`); each of them held
        until the head's Review 1 comment (ADR-902, `Head.held`). A check already in `runs` is not added again. The
        head's archive is fetched when a check is added, or a check queued again after a restart
        (`_resume`) waits, and the head has none (its checks had ended, or a restart); False when that failed
        (asked again on the next poll). The head's first run audits it `accepted`. A command that names a check with an
        open run marks that run ordered (`Run.ordered`): a light check paused on a draft without the label `ci` -
        queued, or stopped by `_pause` - is queued to start again. A check that ended is not started twice, except one
        whose status is `error` (a fault of the platform, or `cancelled`): a new command that orders it runs
        it again (`_order_again`), also one whose retry decision still
        waits for the hub's schedule (`Run.awaiting`: the person's command decides, the waiting decision is dropped); a
        handled command is never applied again (`_orders`), so a replay does not. A member's rerun runs a check it names
        again whatever its end was (`runs_again`), and never joins an end the runner kept of the first key. Whether a
        running check a command or a rerun names ended meanwhile is asked first (`_follow`), so none is lost to an end
        the last tick did not see."""
        head.unanswered.clear()
        for run in head.runs:
            orders = self._open_orders(head, run.check)
            named = orders_check(run.check, orders)
            # it may have ended since the last tick; without an answer the order is asked again on the next poll
            # (a start without an answer, `Run.unsure`, may have ended there as well: its repeat says which check it is)
            if named and (
                (run.state == "queued" and run.unsure) or (run.state == "running" and not await self._follow(head, run))
            ):
                head.unanswered |= pending_names(run.check, head.orders)
            shown = STATUS_OF.get(run.state)  # None while the run is open
            if named and shown is not None and (shown == "error" or runs_again(run.check, orders)):
                # without it the hub would show the start `taken` while nothing runs
                self._order_again(head, run)
            if run.state not in FINAL and orders_check(run.check, head.orders):
                # also the run that fulfilled the orders already (`SERVED`): they asked for it
                self._order_run(head, run, head.orders)
            if named:
                self._mark_run(head, run.check, queued=False)
                self._renew_key(head, run, orders)
        known = {run.check.name for run in head.runs}
        wanted = [
            check
            for check in head.checks
            if check.name not in known
            and (
                head.light
                or self._starts_by_order(head, check)
                # an `error` end whose retry decision waited at a restart: restored and judged, also on such a draft
                or self._waits(head.repository, head.number, head.sha, head.version, check.name)
            )
        ]
        for check in wanted:
            self._mark_wanted(head, check)
        if not await self._fetched(head, wanted):
            return False
        if not wanted:
            head.orders.clear()  # names the definition does not know, or checks that already ran: nothing to start
            return True
        now = self.clock()
        if not head.queued_at:
            head.queued_at = format_time(datetime.fromtimestamp(self.wall(), UTC))
        head.runs.extend(self._new_run(head, check, now) for check in wanted)
        head.orders.clear()
        if not await self._accepted(head, len(wanted)):
            self.log(f"ci.checks_added number={head.number} checks={len(wanted)}")
        await self._post(head)
        return True

    def _mark_wanted(self, head: Head, check: Check) -> None:
        """Keep whether the check the head has no run of yet is queued for starts of ADR-4463 alone (`PollOnly.runs`);
        one restored for its waiting retry decision keeps what is known of it."""
        kept = self.poll_only.get((head.repository.key, head.number))
        if kept is not None and head.light:
            kept.runs.discard(check.name)
        elif self._starts_by_order(head, check):
            self._mark_run(head, check, queued=True)

    async def _fetched(self, head: Head, wanted: Sequence[Check]) -> bool:
        """Fetch the head's archive when it has none and a check needs it: one of `wanted`, or a queued one, whoever
        ordered it. False when that failed (asked again on the next poll). It is the transfer of the code the check runs
        on, no fact GitHub is asked for (ADR-2032 section 5), so a start of ADR-4463 causes it as every other one does
        on a followed head; it is deleted once every check of the head has ended (`_advance`), and none is fetched ahead
        or kept for a start that may come. A check that starts nowhere because it was ordered for another workgroup
        than the one that bears the run now (`_borne_by_another`) needs no code either: while no other check waits,
        GitHub is not asked for the archive (KONZEPT E-93), and the start that releases the check fetches it."""

        def held(check: Check, ordered: bool) -> bool:
            # an order for nobody starts nowhere also while the head's bearer is not known yet
            return ordered and (self._bearer_changed(head, check) or self._named_nobody(head, check))

        fresh = [check for check in wanted if not held(check, self._starts_by_order(head, check))]
        queued = [run for run in head.runs if run.state == "queued" and not held(run.check, run.ordered)]
        if head.archive is not None or not (fresh or queued):
            return True
        target = self.config.spool / f"{secrets.token_hex(12)}.tar.gz"
        try:
            await self.github.archive(head.repository, head.sha, target)
        except GitHubUnavailable as error:
            self.metrics.github["archive"] += 1
            self.log(f"ci.github_failed call=archive error={error.kind}")
            head.archive_error = error.kind  # a queued check of a followed head names it (`_start`)
            return False
        head.archive, head.archive_error = target, None
        return True

    def _order_again(self, head: Head, run: Run) -> None:
        """A new manual command names a check of the head whose status is `error` (ADR-889 manual start, module
        docstring step 2a), or a member's rerun names a
        check whatever its end was (`runs_again`): the ended run is
        replaced by a new one under a new key (`Run.attempt`), queued and ordered, its status `pending` "queued" until
        it starts, with the hub's retry schedule counted anew. It waits for the head's Review 1
        comment like every check, also when an admin's start had released the ended run (`Exemption`), unless a
        new one released this order; a person's command is what starts it, never the controller by itself."""
        self._mark_run(head, run.check, queued=True)
        self._next_key(head, run)
        self._pass(head)
        run.tries, run.not_before, run.not_before_wall, run.awaiting = 0, None, None, None
        run.again, run.final = None, False
        run.check_id, run.started_at, run.state, run.reason, run.ready = None, None, "queued", None, False
        run.audited = False
        run.queued_at = self.clock()
        run.want = ("pending", "queued")
        self.log(f"ci.check_ordered_again number={head.number} check={run.check.name}")

    async def _accepted(self, head: Head, checks: int) -> bool:
        """Audit the head `accepted` with its first runs in this start - added by `_grow_runs`, or taken over from the
        ledger (`_adopt`) - and count it; False when it was accepted already or has no owner. A row the runner does not
        take now is sent again on later ticks until it does (`_audit_row`, `_send_audits`)."""
        attribution = head.attribution
        if head.started or attribution is None:
            return False
        head.started = True
        self.metrics.accepted += 1
        rule = f" rule={RELEASE_RULE}" if attribution.release else ""
        self.log(f"ci.head_accepted number={head.number} checks={checks} task_id={attribution.owner.task_id}{rule}")
        await self._audit(
            attribution.owner.task_id,
            (head.repository, head.number, head.sha),
            "accepted",
            basis=attribution.basis,
            reason=RELEASE_RULE if attribution.release else None,
        )
        return True

    # -- checks ----------------------------------------------------------------------------------------------------

    async def announce(self) -> None:
        """Name the app to the runner (`app`): the merge gate counts only the statuses of `<slug>[bot]`. The slug is
        read at GitHub once; the runner keeps it in memory only, so it is named again on every tick."""
        if self.app is None:
            return
        if self.slug is None:
            try:
                self.slug = await self.app()
            except GitHubUnavailable as error:
                self.metrics.github["app"] += 1
                self.log(f"ci.github_failed call=app error={error.kind}")
                return
        try:
            await self._call("app", slug=self.slug)
        except (LinkDown, LinkRefused):
            return  # the runner is away or refuses: the gate refuses until a later tick names the app

    async def advance(self) -> None:
        """Name the app (`announce`), post the leftovers of superseded heads again (`_flush`), report again what heads
        that ended still owe (`ending`), start queued checks while there is capacity and their head has its Review 1
        comment, read the running ones, post the statuses. First, though, the cancels and the audit rows the runner has
        not taken yet are sent again (`_send_cancels`, `_send_audits`), and last the ledger is written when it changed
        (`_save_ledger`). Before that the pull requests the runner did not answer for are taken again (`_ask_missed`),
        behind the checks, which never wait for it."""
        self.advanced_at = self.clock()
        self._load_ledger()
        await self._send_cancels()
        await self._send_audits()
        try:
            await self._advance()
            await self._ask_missed()
        finally:
            self._save_ledger()

    async def _ask_retry(self) -> tuple[bool, Mapping[str, Any] | None]:
        """The hub's retry schedule of checks, read from the runner on every tick (`retry`, `area.schedule_of`), and
        whether it is known: `(True, None)` when the runner hands none (an older hub, or an older runner that answers
        `unknown_op`) - then no check is repeated; `(False, None)` while the runner has no device state yet
        (`not_ready`, after its start) or is away - then the retry decision of an `error` end waits (`Run.awaiting`).
        The same call names the organization of `task_url` and takes its current name (`org_name`); an older runner
        reads past it and answers none."""
        segment = self.config.org_segment
        try:
            answer = await (self._call("retry") if segment is None else self._call("retry", org=segment))
        except LinkDown:
            return False, None
        except LinkRefused as refused:
            return refused.code != NOT_READY, None
        self.org_name, self.org_asked = org_name_of(answer.get("org")), True
        found = answer.get("retry")
        return True, found if isinstance(found, Mapping) else None

    async def _advance(self) -> None:
        await self.announce()
        self.schedule_known, self.schedule = await self._ask_retry()
        await self._flush()
        ending: list[tuple[Head, float]] = []
        for head, since in self.ending:
            if await self._report(head):
                continue
            if self.clock() - since < ENDING_KEEP_S:
                ending.append((head, since))
            else:
                self.log(f"ci.report_dropped number={head.number}")
        self.ending = ending
        fits: dict[int, tuple[str, str] | None] = {}
        # by rank, then by the time of the Review 1 comment (`Head.order`); `sorted` keeps the order of acceptance. Once
        # a check of a head found no room, or no answer of the runner's `capacity`, no later head starts a check in this
        # tick: a smaller check of a lower rank never takes the room a larger one ahead of it waits for (ADR-817); the
        # head's own other checks may start. `ahead` is that first check's wait, which the later heads' checks name.
        ahead: tuple[str, str] | None = None
        for head in sorted(self.heads.values(), key=lambda found: found.order):
            review_wait: tuple[str, str] | None = None
            queued = [run for run in head.runs if run.state == "queued"]
            if queued:  # nothing starts on a remembered Review 1
                read = not all(self._for_poll_only(head, run) for run in queued)
                place = (head.repository, head.number, head.sha)
                _source, review_wait = await self._review1(*place, head=head, read=read)
            self._pass(head)
            found = await self._advance_runs(head, fits, ahead, review_wait=review_wait)
            ahead = ahead or found
            await self._post(head)
            if head.done:
                self._drop_archive(head)

    async def _advance_runs(
        self,
        head: Head,
        fits: dict[int, tuple[str, str] | None],
        ahead: tuple[str, str] | None,
        *,
        review_wait: tuple[str, str] | None = None,
    ) -> tuple[str, str] | None:
        """Hold, start or follow each check of the head (`advance`); `ahead`: the wait `(WAITS code, text)` of a check
        of an earlier head that found no room or no answer of the runner, so none of this head starts. The wait of the
        first check of this head that found either, else None. A queued check that may start but does not names why in
        its status (`_wait`): behind an earlier head's wait for the runner the same runner reason (`WAIT_RUNNER`) - the
        runner is away for every head alike -, behind its wait for room `WAIT_BEHIND`. A held check names the runner's
        wait of this tick's Review 1 read (`review_wait`, `_review1`) while the runner did not answer it, else
        `HELD`."""
        deferred: tuple[str, str] | None = None
        for run in head.runs:
            if run.awaiting is not None:
                self._judge(head, run, run.awaiting)
                continue
            if head.held(run):
                self._hold(run, review_wait, head.held_text)
            elif head.paused(run):
                self._unwait(run)
                run.want = ("pending", PAUSED)
            elif run.state == "queued":
                stale = run.want is not None and run.want[1].startswith((HELD, HELD_RECORD, PAUSED))
                if stale or run.held_wait:
                    self._unwait(run)  # the runner's reason of a hold is gone once Review 1 counts (`_hold`)
                    run.want = ("pending", "queued")  # Review 1 or the label is there: it waits for capacity only
                if run.not_before is not None and self.clock() < run.not_before:
                    continue  # the hub's schedule queued it again: it waits out its backoff, holding no room
                if ahead is not None:
                    self.metrics.deferred += 1
                    behind = (WAIT_BEHIND, "an earlier pull request waits for room first")
                    self._wait(run, *(ahead if ahead[0] == WAIT_RUNNER else behind))
                else:
                    kept = await self._start(head, run, fits)
                    deferred = deferred or kept
            elif run.state == "running":
                await self._follow(head, run)
        return deferred

    def _hold(self, run: Run, review_wait: tuple[str, str] | None, held: str = HELD) -> None:
        """A held check waits for its Review 1 alone (a head's `reviewed` goes back to False when `_review1` holds it
        again): while the runner did not answer this tick's read (`review_wait`, `WAIT_RUNNER`) its status names the
        runner's reason, one status per change (`_wait`); else `held` (`Head.held_text`: `HELD`, or `HELD_RECORD`
        while the review records decide), and its wait is shown anew once released."""
        self.metrics.held += 1
        if review_wait is not None:
            if not run.held_wait:
                self._unwait(run)  # a fresh hold: no wait from before it stays shown
            self._wait(run, *review_wait)
            run.held_wait = True
            return
        self._unwait(run)
        run.want = ("pending", held if run.unreleased is None else f"{held}; {run.unreleased}")

    def _wait(self, run: Run, code: str, why: str) -> None:
        """The queued check may start but did not on this tick (`WAITS`): its status says why and since when, e.g.
        `queued: no room for a 4-core CI VM on this device (memory) since 11:50 UTC`. Another reason replaces the shown
        one only after `poll_seconds` (`Run.wait_at`), and an unchanged text posts nothing again (`_post`), so a waiting
        check costs GitHub one status per change, not one per tick."""
        now = self.clock()
        if run.wait_since is None:
            run.wait_since = self.wall()
        text = fitted(f"{why} since {clock_of(run.wait_since)}")
        if run.waiting == (code, text):
            return
        if run.waiting is not None and run.wait_at is not None and now - run.wait_at < self.config.poll_seconds:
            return
        run.waiting, run.wait_at = (code, text), now
        run.want = ("pending", fitted(f"queued: {text}"))

    @staticmethod
    def _unwait(run: Run) -> None:
        """The check no longer waits for room, the runner or GitHub (it started, ended or is paused): a later wait
        counts its "since" anew and posts its reason again."""
        run.waiting = run.wait_since = run.wait_at = None
        run.held_wait = False

    async def _review1(
        self, repository: Repository, number: int, sha: str, *, head: Head | None, read: bool = True
    ) -> tuple[str | None, tuple[str, str] | None]:
        """The one rule "is this head reviewed now?" of the gate (`_gate`) and of every queued check (`_advance`): what
        counts the Review 1 of the head `sha` of the pull request `number` now (`BY_RELEASE`, `BY_RECORD`, `BY_COMMENT`;
        `BY_GITHUB` for a head the controller does not follow while the comments decide), None while nothing does, and
        the runner's wait (`WAIT_RUNNER`) when its answer did not come.

        - A head of the release rule counts as before (ADR-957) and asks nothing.
        - An admin's start past the review rule (ADR-4463) is no review and changes nothing here: it releases the checks
          it orders alone (`Head.passed`), so a Review 1 that comes later counts for the gate and every other check.
        - Every other head asks the runner's `review` first, every time; its answer alone names the rule
          (docs/platform/pull-request-records.md, switch `records_decide`), and no earlier answer or switch is reused.
          Only a clean record whose answer came too late is given to the next question (`ci.beside`, 30 s at most).
        - `records` true: only the hub's clean Review 1 record counts - no record, a record that no longer counts or an
          answer the hub could not read holds, with the reason logged.
        - `records` false or absent in an answer, and the refusal `unknown_op` of an older runner: the comment rule
          (`_by_comments`), where a comment the comment rule counted stays counted without a new read at GitHub.
        - No answer - the runner away, `not_ready`, `internal` or any other refusal - holds, logs why and names the
          runner's wait; the next poll or tick asks again. This differs from before the review records while the switch
          is off: a runner that is away or refuses holds a start until it answers again - a delay, never a wrong start.

        `Head.reviewed` is only what the last answer said (`_judged`): nothing that starts something relies on it.
        Without `read` GitHub is not asked: every queued check waits for a start of ADR-4463 alone (`_for_poll_only`),
        and the comment rule then counts what the regular poll read (`_gate`)."""
        if head is not None and head.reviewed_by == BY_RELEASE:
            return BY_RELEASE, None
        try:
            answer = await self._call("review", repo=repository.repo, sha=sha, number=number)
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.review_unknown number={number} error={type(error).__name__}")
            if not isinstance(error, LinkRefused) or error.code != "unknown_op":
                return self._judged(head, None, "runner"), (WAIT_RUNNER, runner_text("review", error))
            answer = {}  # an older runner without `review`: the comment rule
        if head is not None:
            head.records = answer.get("records") is True  # what a held check of the head waits for (`held_text`)
        if answer.get("records") is not True:
            known = answer.get("first") is True
            found = await self._by_comments(repository, number, sha, head=head, first=known, read=read)
            return self._judged(head, found, "no_comment"), None
        unread, record = answer.get("unread"), answer.get("record")
        if unread is not None:
            record = unread if isinstance(unread, str) and UNREAD_CODE.fullmatch(unread) else "unknown"
            self.log(f"ci.review_unread number={number} why={record}")
        elif answer.get("first") is True:
            return self._judged(head, BY_RECORD), None
        why = record if isinstance(record, str) and UNREAD_CODE.fullmatch(record) else "missing"
        return self._judged(head, None, why), None

    async def _by_comments(
        self, repository: Repository, number: int, sha: str, *, head: Head | None, first: bool, read: bool = True
    ) -> str | None:
        """The comment rule of Review 1 (ADR-655), unchanged by the review records: this device's record of the
        defect-free Review 1 comment (`first`, the runner's `review`), else GitHub at most once per `poll_seconds`
        (`first_review`, a Review 1 comment posted on another device; spec 16 section 18.6). A head whose Review 1 the
        comment rule counted keeps it; a head the controller does not follow is the gate's to read (`BY_GITHUB`,
        `_gate_outcome`). A GitHub that does not answer holds the checks."""
        if head is None:
            return BY_GITHUB
        if head.reviewed_by == BY_COMMENT:
            return BY_COMMENT
        if first:
            self.log(f"ci.review_found number={number} source=runner")
            return BY_COMMENT
        now = self.clock()
        if not read or (head.review_read_at is not None and now - head.review_read_at < self.config.poll_seconds):
            return None
        head.review_read_at = now
        try:
            found = await self.github.first_review(repository, number, sha)
        except GitHubUnavailable as error:
            self.metrics.github["review"] += 1
            self.log(f"ci.github_failed call=review error={error.kind}")
            return None
        if found:
            self.log(f"ci.review_found number={number} source=github")
        return BY_COMMENT if found else None

    def _judged(self, head: Head | None, source: str | None, why: str = "") -> str | None:
        """Keep `_review1`'s answer on the followed head (`Head.reviewed`, `reviewed_by`, `reviewed_at`) and return
        it: a Review 1 that counted and no longer does is logged as taken back with the reason (`ci.review_revoked`),
        its queued checks are held again and its running ones go on; one a record counts anew is logged as found."""
        if head is None or source in (BY_GITHUB, head.reviewed_by):
            return source
        if source is None:
            self.log(f"ci.review_revoked number={head.number} by={head.reviewed_by} why={why or 'none'}")
        else:
            head.reviewed_at = self.clock()
            if source == BY_RECORD:
                self.log(f"ci.review_found number={head.number} source=records")
        head.reviewed, head.reviewed_by = source is not None, source
        return source

    async def _room(self, cpus: int, size: Mapping[str, Any]) -> tuple[str, str] | None:
        """Whether a CI VM of `cpus` cores would start now (`capacity`): None when it would, else why not as
        `(WAITS code, text)` - no room and what the runner named against it (`area.ROOM_REASONS`; an older runner
        names nothing), or the runner that did not answer in time, is away or refused the look."""
        try:
            answer = await self._call("capacity", **size)
        except (LinkDown, LinkRefused) as error:
            return WAIT_RUNNER, runner_text("capacity", error)
        if answer.get("fits") is True:
            return None
        reason = answer.get("reason")
        return WAIT_ROOM, room_text(cpus, reason if isinstance(reason, str) else None)

    async def _elsewhere(self, head: Head, size: Mapping[str, Any]) -> bool:
        """ML-20: whether another device of the pull request's workgroup has room for the check this device has none for
        (the runner's `capacity` with the owner answers `elsewhere`); False also for a head without its owner or archive
        and a GitHub client without the download link (`_link_away`), so the check waits for room here as before."""
        if getattr(self.github, "archive_url", None) is None or head.attribution is None or head.archive is None:
            return False
        try:
            answer = await self._call("capacity", **size, owner=head.attribution.owner.body())
        except (LinkDown, LinkRefused):
            return False
        return answer.get("elsewhere") is True

    async def _link_away(self, head: Head) -> str | None:
        """The head's download link for the device that has room (`_elsewhere`), None when GitHub did not give it. Asked
        only for a check that goes there now (`_place`, `_link_spent`): a check that may not start causes no read
        (KONZEPT E-93)."""
        try:
            # `archive_url` is not in the protocol of the client.
            url = await getattr(self.github, "archive_url")(head.repository, head.sha)  # noqa: B009
        except GitHubUnavailable as error:
            self.metrics.github["archive"] += 1
            self.log(f"ci.github_failed call=archive_url error={error.kind}")
            return None
        return url if isinstance(url, str) else None

    async def _place(
        self, head: Head, run: Run, size: Mapping[str, Any], fits: dict[int, tuple[str, str] | None]
    ) -> tuple[tuple[str, str] | None, tuple[str, str] | None, str | None]:
        """Where a VM for the check fits, as `(wait, away, url)`: `wait` when nowhere, `away` the wait for room here of
        a check that goes to another device (`_elsewhere`) with its download link `url`. A check that starts by an
        admin's release alone gets the link only once that is spent (`_link_spent`), so `url` is None for it."""
        cpus = run.check.cpus
        if cpus not in fits:
            fits[cpus] = await self._room(cpus, size)
        kept = fits[cpus]
        if kept is None or kept[0] != WAIT_ROOM or not await self._elsewhere(head, size):
            return kept, None, None
        if not head.reviewed:
            return None, kept, None
        url = await self._link_away(head)
        return (kept, None, None) if url is None else (None, kept, url)

    async def _link_spent(self, head: Head, run: Run, away: tuple[str, str], fresh: bool) -> str | None:
        """The download link of a check whose release was spent just now. Without one nothing is sent, so the release
        is given back and the check waits (`away`) for the next tick, as unsure as it was before (`fresh`: it was
        not): an earlier `check` without an answer may still have begun under this key."""
        url = await self._link_away(head)
        if url is None:
            run.unsure = not self._unspend(head, run) or not fresh
            if fresh:
                self._unfulfilled(head, run)
            self.metrics.deferred += 1
            self._wait(run, *away)
        return url

    async def _start(self, head: Head, run: Run, fits: dict[int, tuple[str, str] | None]) -> tuple[str, str] | None:
        """Start the check when a VM of its cores fits; its wait `(WAITS code, text)` when it waits for room or for the
        runner's answer to `capacity` (`advance` then starts no check of a later head in this tick, and their status
        names it, `_advance_runs`), else None. A check that does not start names why (`_wait`).

        What may not start looks for no room and asks GitHub for no download link (`_held_before_room`). For the same
        reason a check that starts by an admin's release alone gets the link only after the release was spent (`_spend`,
        `_link_spent`): while the ledger takes nothing, GitHub is not asked (KONZEPT E-93)."""
        if await self._held_before_room(head, run):
            return None
        cpus = run.check.cpus
        # a former size name goes to the runner as it is: it reads it by its device's class (ADR-1085 D10)
        size: dict[str, Any] = {"cpus": cpus} if run.check.size is None else {"size": run.check.size}
        kept, away, url = await self._place(head, run, size, fits)
        if kept is not None:
            self.metrics.deferred += 1
            self._wait(run, *kept)
            return kept
        if self._not_ready(head, run) or head.archive is None or head.attribution is None:
            self.metrics.deferred += 1
            return None  # nothing this head could start: it holds no room the heads after it need
        fresh = not run.unsure
        if fresh:  # else this call may join a run that began before the order came
            self._fulfilled(head, run)
        if not self._spend(head, run):
            if fresh:
                self._unfulfilled(head, run)
            return None  # the key it got here has no release, or the ledger does not take it: nothing was sent
        if away is not None and url is None:
            url = await self._link_spent(head, run, away, fresh)
            if url is None:
                return away
        if away is None:
            fits.pop(cpus)  # this check takes the room: the next one asks again
        check = run.check
        self._begin_left(head, run)
        try:
            answer = await self._call(
                "check",
                owner=head.attribution.owner.body(),
                archive=head.archive.name,
                key=self._key(head, run),
                head=head.facts(),
                check={
                    "name": check.name,
                    "command": check.command,
                    "cwd": check.cwd,
                    **size,
                    "timeout_seconds": check.timeout_seconds,
                },
                # ML-20: no room here, another device has: the head's download link goes with the check
                **({} if url is None else {"fetch": {"url": url}}),
            )
        except LinkDown as error:
            # the runner is away or did not answer in time: asked again on the next tick under the same key, which joins
            # a check the runner did take meanwhile (the area joins a key that runs or ran); one an admin released is
            # only asked for from now on (`_ask_spent`), unless its start never left; what was unsure before stays so
            run.unsure = not (isinstance(error, LinkUnreached) and self._unspend(head, run)) or not fresh
            self._wait(run, WAIT_RUNNER, runner_text("check", error))
        except LinkRefused as refused:
            await self._start_refused(head, run, refused.code)
        else:
            self._began(head, run, answer)
        return None

    async def _start_refused(self, head: Head, run: Run, code: str) -> None:
        """The runner refused the start of the check: it ends with the code, except under a closed key (`_reopen`)."""
        self.metrics.failures[code] += 1
        self.log(f"ci.check_refused number={head.number} check={run.check.name} code={code}")
        if code == KEY_CLOSED:
            self._reopen(head, run)
            return
        run.unsure = False
        self._drop_release(head, run.check.name)  # it was spent on this start: another one needs its own
        self._unfulfilled(head, run)  # no run began: its orders still wait for one
        await self._ended(head, run, {"state": "error", "reason": code})

    def _reopen(self, head: Head, run: Run) -> None:
        """The runner closed the key of this start (`joined`, `_ask_spent`) before the pull request left and came back,
        which forgot that the key was used: nothing began under it, so the check stays queued under the next key and
        starts on the next tick. An admin's release spent on this start did not start anything and goes along."""
        found, name = self._exempt(head), run.check.name
        released = self._unspend(head, run)
        run.unsure = False
        self._unfulfilled(head, run)
        run.attempt = self._next_attempt(head, run)
        if released and found is not None:
            found.runs[name] = run.attempt

    def _not_ready(self, head: Head, run: Run) -> bool:
        """Whether the head lacks what a check needs besides room, which the wait of the run then names."""
        if head.attribution is None:
            self._wait(run, WAIT_OWNER, "owner of the pull request not known yet")
        elif head.archive is None:
            self._wait(run, WAIT_GITHUB, github_text(head.archive_error))
        else:
            return False
        return True

    async def _held_before_room(self, head: Head, run: Run) -> bool:
        """Whether the check starts nowhere, whatever room there is: one whose release is spent is only asked for
        (`_ask_spent`), and one ordered for another workgroup than the one that bears the run now waits."""
        spent = self._exempt(head)
        if spent is not None and spent.asked(run):
            await self._ask_spent(head, run)
            return True
        if self._borne_by_another(head, run):
            self.metrics.deferred += 1
            return True
        return False

    def _borne_by_another(self, head: Head, run: Run) -> bool:
        """Whether the check was ordered for another workgroup than the one that bears the run now (`_bearer_changed`),
        which its wait then names."""
        if not run.ordered or not self._bearer_changed(head, run.check):
            return False
        if self._named_nobody(head, run.check):
            self._wait(run, WAIT_OWNER, "its start named no workgroup: start the check again")
        else:
            self._wait(run, WAIT_OWNER, "it was started for another workgroup than the one that bears the run now")
        return True

    def _began(self, head: Head, run: Run, answer: Mapping[str, Any]) -> None:
        """The runner took the check: its release, if it had one, ends with the answer (`Exemption`)."""
        run.unsure, run.unreleased = False, None
        self._drop_release(head, run.check.name)
        self._unwait(run)
        run.check_id, run.started_at, run.state = str(answer["check_id"]), self.clock(), "running"
        run.cpus = _reported_cpus(answer)
        run.not_before = run.not_before_wall = None
        run.again = None
        run.want = ("pending", "running")
        self.metrics.observe(self.metrics.pickup, run.started_at - run.queued_at)
        self.log(f"ci.check_started number={head.number} check={run.check.name} check_id={run.check_id}")

    async def _follow(self, head: Head, run: Run) -> bool:
        """Take the state of a started check from the runner; False when it did not answer."""
        try:
            answer = await self._call("result", check_id=run.check_id)
        except LinkDown:
            return False
        except LinkRefused as refused:
            reason = RUNNER_RESTARTED if refused.code == "not_found" else refused.code
            await self._ended(head, run, {"state": "error", "reason": reason})
            return True
        if answer.get("state") == "running":
            run.ready = True  # its VM is ready and the command began: the page shows its start (`_report`)
        if answer.get("state") in FINAL:
            await self._ended(head, run, answer)
        return True

    async def _ended(self, head: Head, run: Run, answer: Mapping[str, Any]) -> None:
        """A check ended: its end is audited and counted at once (`_take_end`), then the hub's schedule decides whether
        it runs again (`_again`). While the schedule is not known (the runner has no device state yet after its start)
        the decision of an `error` waits (`Run.awaiting`, `_judge`): its status says so, and it is judged on a later
        tick, at the latest after `UNJUDGED_KEEP_S` as without a schedule."""
        await self._take_end(head, run, answer)
        if run.state == "error" and not self.schedule_known:
            self.log(f"ci.check_unjudged number={head.number} check={run.check.name}")
            self._await(run, self.clock(), self.wall())
            return
        self._again(head, run)

    @staticmethod
    def _await(run: Run, since: float, wall: float, status: tuple[str, str] | None = None) -> None:
        """Let the retry decision of the run's `error` end wait for the hub's schedule (`Run.awaiting`); its status
        meanwhile says so."""
        found = status if status is not None else run.want
        run.awaiting = Awaiting(since, wall, found if found is not None else ("error", "error"))
        run.want = ("pending", f"ended ({run.reason or 'unknown'}), waiting for the retry schedule")

    def _judge(self, head: Head, run: Run, awaiting: Awaiting) -> None:
        """Judge the waiting retry decision of the run (`awaiting`, its `Run.awaiting`) once the hub's schedule, or its
        definite absence, is known, or once it waited `UNJUDGED_KEEP_S` (then as without a schedule: the check stays
        `error`, a person's command runs it again). A check a restart of the runner cut waits without that limit: a
        runner that is slow to come back never makes its end final. The end was audited when it came; judging it audits
        nothing."""
        late = run.reason != RUNNER_RESTARTED and self.clock() - awaiting.since >= UNJUDGED_KEEP_S
        if not (self.schedule_known or late):
            return
        if late and not self.schedule_known:
            self.log(f"ci.check_unjudged_ended number={head.number} check={run.check.name}")
        run.awaiting, run.want = None, awaiting.status
        self._again(head, run)

    async def _take_end(self, head: Head, run: Run, answer: Mapping[str, Any]) -> None:
        """Take the end of a check as the runner answered it: its state, reason and status, the metrics, the log
        `ci.check_ended` and the audit row `ended` (once per run, `Run.audited`)."""
        state = str(answer.get("state"))
        reason = answer.get("reason") if isinstance(answer.get("reason"), str) else None
        duration = answer.get("duration_ms")
        duration_ms = duration if isinstance(duration, int) and not isinstance(duration, bool) else 0
        run.state, run.reason = state, reason
        self._unwait(run)
        run.want = (STATUS_OF[state], describe(state, reason, duration_ms, answer.get("summary")))
        self.metrics.ended[state] += 1
        if run.started_at is not None:
            self.metrics.observe(self.metrics.duration, self.clock() - run.started_at)
        workvm, job, named = answer.get("workvm_id"), answer.get("job_id"), answer.get("check_id")
        self.log(f"ci.check_ended number={head.number} check={run.check.name} state={state}")
        await self._audit_end(
            head,
            run,
            duration_ms=duration_ms,
            workvm_id=workvm if isinstance(workvm, str) else None,
            job_id=job if isinstance(job, str) else None,
            # the area that names the check in its answer takes the key (CI-LOGS); an older one names none
            check_id=named if isinstance(named, str) else None,
        )

    @staticmethod
    def _name_attempts(run: Run) -> None:
        """The `error` of a check the schedule ran more than once names its runs ("... after N attempts")."""
        if run.tries and run.want is not None:
            state, description = run.want
            run.want = (state, f"{description} after {run.tries + 1} attempts")

    def _again(self, head: Head, run: Run) -> None:
        """Carry out the hub's retry schedule (`schedule`, contracts/changes/CI-RETRY.md) for a check that just ended
        and was audited: one that ended `error` with a reason the schedule lists and ran fewer than its `attempts`
        times is queued again under a new key (`Run.attempt`) that starts no earlier than `backoff_s[n - 1]` seconds
        from now (the last value for every later retry), its status `pending` "retry <n>/<attempts> after <reason>";
        once it ran `attempts` times its `error` names them. A run that ended with a reason of `uncounted` (a restart
        of the runner cut it, so it gave no result) uses up none of the `attempts`: the check runs again however often
        that happens, under the number it had. That run also fulfils an order of the check that waited for
        the runner's answer (`_fulfilled`). A check that failed, timed out, passed or was cancelled,
        an `error` the schedule does not list, and every check while no schedule came (an older hub or runner) stay as
        they ended. The device decides none of this: the hub sent the reasons, the bound and the waits (KONZEPT E-76,
        ADR-820 section 4)."""
        schedule = self.schedule
        if run.state != "error":
            return
        # a run judged for good before a restart (`Run.final`) is restored as ended and never ends here again
        if schedule is None or run.reason not in schedule["reasons"]:
            run.final = True
            return
        counted = run.reason not in schedule.get("uncounted", ())
        if counted and run.tries + 1 >= schedule["attempts"]:
            run.final = True
            self._name_attempts(run)
            return
        waits = schedule["backoff_s"]
        wait = waits[min(run.tries, len(waits) - 1)]
        reason = run.reason
        run.tries += counted
        self._next_key(head, run)
        run.check_id, run.started_at, run.state, run.reason, run.ready = None, None, "queued", None, False
        run.audited = False  # the next run is audited when it ends
        run.queued_at = self.clock()
        run.not_before = self.clock() + wait
        run.not_before_wall = self.wall() + wait  # the ledger keeps it: a restart waits out the rest (`_resume`)
        run.again = (str(reason), int(schedule["attempts"]))  # the ledger keeps it: a restart shows the same status
        run.want = again_status(run)
        self._fulfilled(head, run, begins=False)
        self.log(
            f"ci.check_again number={head.number} check={run.check.name} run={run.tries + 1} reason={reason}"
            f" wait_s={wait}"
        )

    async def _audit_end(
        self,
        head: Head,
        run: Run,
        *,
        duration_ms: int | None,
        workvm_id: str | None,
        job_id: str | None = None,
        check_id: str | None = None,
    ) -> None:
        """The audit row `ended` of the run, once (`Run.audited`). `job_id` and `check_id` (the row's log reference,
        ADR-080 clarification of 2026-12-16) only when the area's answer named them: an area before them refuses a
        detail with the key, so no row is lost in any update order."""
        if run.audited or head.attribution is None:
            return
        run.audited = True
        await self._audit(
            head.attribution.owner.task_id,
            (head.repository, head.number, head.sha),
            "ended",
            check=run.check.name,
            result="ok" if run.state == "passed" else "failed",
            reason=run.reason,
            state=run.state,
            # the cores the runner started the check with; the definition's reading for a check that never started
            # (or a runner from before it reported them)
            cpus=run.check.cpus if run.cpus is None else run.cpus,
            duration_ms=duration_ms,
            workvm_id=workvm_id,
            job_id=job_id,
            check_id=check_id,
            basis=head.attribution.basis,
        )

    async def _post(self, head: Head) -> None:
        """Report the head's checks for its page (`_report`) first, then post every status of the head that GitHub does
        not have yet (module docstring): per check while the repository's `statuses` names them, the aggregate
        `agent/ci` while it names that. So the run's first event is normally on its way before a status can name its
        page; a runner that is away or refuses the report does not hold the statuses back (ADR-691 section 3). The
        statuses of the checks - `agent/<name>` and the aggregate - link to the head's page (`target`); a status of a
        head without checks (an invalid definition) links to the task."""
        entered = self._enter(head)
        await self._report(head)
        if not entered:
            return  # asked again on the next tick
        link = self.link_of(head)
        for context, state, description in list(head.extra):
            if await self._status(head, context, state, description, link):
                head.extra.remove((context, state, description))
        page = self.target(head)
        for run in head.runs:
            self._order(head, run)
            owed = head.says(run) and run.want != run.posted
            if owed and run.want is not None and self._may_say(head, run.check.context):
                state, description = run.want
                text, basis = stamped(head.version, description), SAVED if run.saved else NEW
                if await self._status(head, run.check.context, state, text, page, basis=basis):
                    run.posted, run.withheld = run.want, False
                    self._outdate(head, run)
                    place = (head.repository.key, head.sha, run.check.context)
                    if state in ("success", "failure"):
                        self._replaced(place, state, run.order)
                    self._taken(place, state, run.order)
        if head.sums and self._may_say(head, aggregate.CONTEXT):
            summary = head.summary()
            # a saved result whose own report waits for the hub's record may be overtaken: no success before it is known
            waits = any(run.saved and head.says(run) and run.want != run.posted for run in head.runs)
            if summary == head.summary_posted or (waits and summary[0] == "success"):
                return
            text, basis = stamped(head.version, summary[1]), head.basis(summary[0])
            if await self._status(head, aggregate.CONTEXT, summary[0], text, page, basis=basis):
                head.summary_posted = summary

    def _outdate(self, head: Head, run: Run) -> None:
        """A saved `passed` that gave way to another controller's report counts as not passed (`Run.outdated`)."""
        if run.saved and run.state == "passed" and self.runs is not None:
            run.outdated = self.runs.overtaken(head.repository, head.sha, run.check.context)

    async def _last_word(
        self,
        head: Head,
        context: str,
        word: tuple[str, str],
        *,
        order: int = 0,
        note: str = NEW_DEFINITION,
        basis: str = NEW,
    ) -> None:
        """Post the last status (`word`: state and description) of a superseded head on `context` (a check's own or
        the aggregate), and keep it for later ticks until GitHub takes it (`_leave`, `_flush`), unless it gives way to
        another pull request on the commit (`_yields`, `_may_say`)."""
        state, description = word
        item = Leftover(
            head.repository,
            head.sha,
            context,
            state,
            stamped(head.version, description),
            self.target(head),
            self.clock(),
            head.number,
            order,
            note,
            party=head.number,
            alone=not self._names(head.repository, context),
            basis=basis,
        )
        if self._may_say(head, context) and not self._yields(item, head.number):
            self._leave(item)
            await self._flush(item)

    def _order(self, head: Head, run: Run) -> int:
        """The place of the check's status (`Run.want`) in the order in which the statuses of all checks arose, given
        when the controller first posts it, whether GitHub takes it or not."""
        if run.want == run.counted:
            return run.order
        self.orders += 1
        run.counted, run.order, run.withheld = run.want, self.orders, False
        if run.want is not None and head.says(run) and run.want[0] in ("failure", "error"):
            place = (head.repository.key, head.sha, run.check.context)
            self.fallen.setdefault(place, {})[head.number] = run.order
        return run.order

    def _replaced(self, place: tuple[str, str, str], state: str, order: int) -> None:
        """GitHub took a check's result (`state`) with this `order` on `place`: an older status of another pull request
        that was to be posted once more (`Run.withheld`) is not owed any more,
        since it would follow that newer result. After a `failure` an `error` still is: it hides no result from the
        merge gate, and it ends a `pending` that may follow. Over a newer `success` it would show an old end."""
        for head in self.heads.values():
            for run in head.runs:
                there = (head.repository.key, head.sha, run.check.context) == place
                owed = state == "failure" and run.want is not None and run.want[0] == "error"
                if there and run.withheld and run.order < order and not owed:
                    run.posted, run.withheld = run.counted, False

    def _taken(self, place: tuple[str, str, str], state: str, order: int) -> None:
        """GitHub took a status (`state`) on `place`, with its `order` when it is the result of a check, else 0. A
        check's `failure` is remembered (`settled`): the merge gate judges by the newest result, so it stands until a
        `success` is taken, also below a later `pending` or `error`."""
        known = self.settled.get(place)
        if state == "success":
            self.settled.pop(place, None)
        elif state == "failure" and order:
            self.settled[place] = (max(order, known[0] if known is not None else 0), True)
        elif known is not None:
            self.settled[place] = (known[0], False)

    def _reporters(self, item: Leftover, number: int) -> list[tuple[Head, Run | None]]:
        """The followed pull requests but `number` that report the context of `item` on its commit, each with the check
        it does so for (None: the aggregate)."""
        found: list[tuple[Head, Run | None]] = []
        for head in self.heads.values():
            if head.number == number or (head.repository.key, head.sha) != (item.repository.key, item.sha):
                continue
            if item.context == aggregate.CONTEXT and head.sums:
                found.append((head, None))
            for run in head.runs:
                if run.check.context == item.context and run.want is not None and head.says(run):
                    found.append((head, run))
        return found

    def _leave(self, item: Leftover) -> None:
        """Keep a last word of a head no longer followed until GitHub takes it (`leftovers`, `_flush`); beyond
        `LEFTOVER_MAX` the oldest is dropped."""
        self.leftovers.append(item)
        if len(self.leftovers) > LEFTOVER_MAX:
            self._drop(self.leftovers[0], "full")

    def _reported(self, item: Leftover, number: int) -> bool:
        """Whether the pull request `number`, whose turn of before a restart ends with `item`, is followed again on the
        same commit and reports that context itself (under a changed definition: the reason why it is invalid, its
        checks, the aggregate). Everything it posts is newer than the statuses of the earlier start, so `item` is not
        posted: it would replace the newer status, which nothing would post again. Another pull request on the same
        commit is judged by `_yields`."""
        head = self.heads.get((item.repository.key, number))
        if head is None or head.sha != item.sha:
            return False
        if item.context == aggregate.CONTEXT and head.invalid:
            return True
        if not self._may_say(head, item.context):
            return False  # it says nothing there (`_post`)
        if item.context == aggregate.CONTEXT and head.sums:
            return True
        return any(run.check.context == item.context and head.says(run) for run in head.runs)

    def _yields(self, item: Leftover, number: int) -> bool:
        """Whether `item`, the last word of the pull request `number`, gives way to another followed pull request that
        reports the context on the same commit. That one posts its status there once more on the next tick (`_post`),
        since the last one GitHub took may be of `number`; an old last word would replace it, and nothing would post it
        again. Beside a `failure` GitHub took (`settled`) `item` gives way to it as well while that is the newest
        status, but for a newer `success` that nothing of another pull request followed, also no result that gave way
        since (`fallen`)."""
        failed = self.settled.get(item.place)
        newest = max(failed[0] if failed is not None else 0, self._fell(item.place))
        if failed is not None and item.state == "success" and item.order > newest:
            others = [run for _head, run in self._reporters(item, number) if run is not None]
            if all(run.order < item.order for run in others):
                return False
        says = any(self._may_say(head, item.context) for head, _run in self._reporters(item, number))
        return (says and self._ask_again(item, number)) or (failed is not None and failed[1])

    def _ask_again(self, item: Leftover, number: int) -> bool:
        """Let the other followed pull requests post their status on the context of `item` once more; whether one does.
        No `success` older than a `failure` GitHub took there (`settled`) is asked for, also when a `pending` or an
        `error` followed it, and while that `failure` is the newest status only results are."""
        failed, newest = self.settled.get(item.place, (0, False))
        asked = False
        for head, run in self._reporters(item, number):
            if run is None:
                head.summary_posted = None
            else:
                state = run.want[0] if run.want is not None else None
                if (state == "success" and run.order < failed) or (newest and state not in {"success", "failure"}):
                    continue
                run.withheld = run.withheld or run.posted == run.want  # a repeat: not owed after a newer result
                run.posted = None
            asked = True
        return asked

    def _fell(self, place: tuple[str, str, str]) -> int:
        """The order of the newest `failure` or `error` of the check on `place` for any pull request (`fallen`)."""
        return max(self.fallen.get(place, {}).values(), default=0)

    def _outlived(self, item: Leftover) -> Leftover | None:
        """`item`, a last word about to be posted (`_flush`) - but no `success` older than a `failure` or an `error` of
        the check there, whether GitHub took it (`settled`) or not (`fallen`): None while a `failure` GitHub took is the
        newest status or such a newer result waits as well, else an `error`, so the check does not stay `pending`."""
        failed = self.settled.get(item.place)
        newest = max(failed[0] if failed is not None else 0, self._fell(item.place))
        if item.state != "success" or item.order >= newest:
            return item
        waits = any(
            other.beside(item) and other.state != "success" and other.order > item.order for other in self.leftovers
        )
        return None if waits or (failed is not None and failed[1]) else self._as_error(item)

    @staticmethod
    def _as_error(item: Leftover) -> Leftover:
        """The `error` posted in place of a last word that is not posted, under the same definition."""
        description = f"{item.description.split(' ', 1)[0]} {item.note}"
        return replace(item, state="error", description=description, order=0)

    def _drop(self, item: Leftover, reason: str) -> None:
        """Give a leftover up."""
        self.leftovers.remove(item)
        self.log(f"ci.leftover_dropped reason={reason}")

    async def _flush(self, only: Leftover | None = None) -> None:
        """Post the leftovers (`Leftover`), or `only` that one, again; each stays until GitHub takes it, refuses it for
        good (`PERMANENT`) or `LEFTOVER_KEEP_S` passed. One the ledger has to name first (`_vouched`) waits for that
        without a limit, and one that goes out only where nobody else has anything (`Leftover.alone`) is forgotten once
        somebody has."""
        now = self.clock()
        for waiting in list(self.leftovers) if only is None else [only]:
            item, name = waiting, check_named(waiting.context)
            names = set[str]() if name is None else {name}
            if item.party and not self._vouched(item.repository, item.party, item.sha, names):
                self.leftovers[self.leftovers.index(item)] = replace(item, since=now)
                continue
            if item.alone and not self._alone(item, item.party):
                self.leftovers.remove(item)
                continue
            if now - item.since >= LEFTOVER_KEEP_S:
                self._drop(item, "expired")
                continue
            word = self._outlived(item)
            if word is None:
                self.leftovers.remove(item)
                continue
            if word is not item:
                self.leftovers[self.leftovers.index(item)] = word
                item = word
            try:
                await self.github.status(
                    item.repository,
                    item.sha,
                    state=item.state,
                    context=item.context,
                    description=item.description,
                    target_url=item.link,
                    basis=item.basis,
                )
            except GitHubUnavailable as error:
                if error.kind == AWAITED and item.basis != NEW:
                    continue  # the hub's record is awaited: no failure of GitHub
                self.metrics.github["status"] += 1
                self.log(f"ci.github_failed call=status error={error.kind}")
                if error.kind in PERMANENT:
                    self._drop(item, error.kind)
                continue
            self.leftovers.remove(item)
            self._taken(item.place, item.state, item.order)
            if item.state in ("success", "failure"):
                self._replaced(item.place, item.state, item.order)

    async def _tidy_runs(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """End every check run nobody will end any more (ADR-4550), after the poll decided on every head and orphan of
        the repository: GitHub keeps an unfinished one for up to 14 days, unlike a `pending` status, which only stands
        on an old commit. That is each unfinished run of a head that is not followed any more (its pull request closed
        or merged, its last word was dropped): `error`, so `cancelled`, with `RUN_ENDED`. One whose last report is an
        end already keeps that text, and only the check run is brought to it (`AppGitHub.owed_end`): a status that says
        the end is not posted again on every poll. The newest run of a check the definition no longer names
        becomes `neutral`, also one that ended red (`_removed`). One another followed pull
        request on the commit reports is brought to what that one says (`_ask_again`). A run waits while a last word
        goes to it (`leftovers`) or the ledger still holds its head (`orphans`, an end whose retry decision
        waits); so does one on whose name a left decision ended without a report, while that head is one of an open pull
        request (`_withheld`): it may be another's. The rest is `AppGitHub.tidy_runs`."""
        if self.runs is None:
            return
        waiting = {orphan.sha for orphan in self.orphans if orphan.repo.lower() == repository.key}
        waiting |= {
            key[2] for key, found in self.ended_runs.items() if key[0] == repository.key and found[6] is not None
        }
        owed = {item.place for item in self.leftovers}
        for key, found in self.ended_runs.items():
            if key[0] == repository.key and self._withheld(key, found):
                owed |= {(key[0], key[2], f"agent/{key[4]}")} if found[8] else set()
                owed |= {(key[0], key[2], aggregate.CONTEXT)} if found[9] else set()
        removed = [
            (sha, context)
            for sha, context in [*(run[:2] for run in self.runs.open_runs(repository)), *self.runs.red_runs(repository)]
            if sha not in waiting
            and (repository.key, sha, context) not in owed
            and self._removed(repository, sha, context)
        ]
        for sha, context in removed:
            await self._end_run(repository, sha, context, self.runs.retire_run(repository, sha, context))
        for sha, context, text in self.runs.open_runs(repository):
            if sha in waiting or (repository.key, sha, context) in owed or (sha, context) in removed:
                continue
            item = Leftover(repository, sha, context, "error", text, None, self.clock())
            reporters = self._reporters(item, 0)
            if any(self._reports_it(head, run, text) for head, run in reporters) or (
                reporters and self._ask_again(item, 0)
            ):
                continue
            report = self.runs.owed_end(repository, sha, context)
            if report is None:
                version = version_in(text)
                word = RUN_ENDED if version is None else stamped(version, RUN_ENDED)
                report = self.github.status(repository, sha, state="error", context=context, description=word)
            await self._end_run(repository, sha, context, report)
        shas = {pull.head_sha for pull in pulls} | waiting | {item[1] for item in owed if item[0] == repository.key}
        await self.runs.tidy_runs(repository, shas)

    async def _end_run(self, repository: Repository, sha: str, context: str, end: Awaitable[None]) -> None:
        """Send the end of a check run; one GitHub refuses for good is forgotten, any other is sent with a later
        poll. One that awaits the hub's record is no failure of GitHub."""
        try:
            await end
        except GitHubUnavailable as error:
            if error.kind == AWAITED:
                return
            self.metrics.github["check_run"] += 1
            self.log(f"ci.github_failed call=check_run error={error.kind}")
            if error.kind in PERMANENT and self.runs is not None:
                self.runs.forget_run(repository, sha, context)

    def _removed(self, repository: Repository, sha: str, context: str) -> bool:
        """Whether the definition no longer names the check: a pull request on the commit is followed under a valid
        definition, and none on it has the check. Nobody will ever report it again, so a run that ended red would hold
        the head for good (`AppGitHub.retire_run`)."""
        heads = [head for (key, _number), head in self.heads.items() if key == repository.key and head.sha == sha]
        valid = bool(heads) and all(head.runs and not head.invalid for head in heads)
        named = {run.check.context for head in heads for run in head.runs}
        # neither the aggregate nor the check of the migrations is in any definition
        return valid and context not in named | {aggregate.CONTEXT, migration_numbers.CONTEXT}

    @staticmethod
    def _reports_it(head: Head, run: Run | None, text: str) -> bool:
        """Whether the text of a check run is what the head reports there (`run`, None: the aggregate), or the head
        still owes a report, which the next tick posts. GitHub's 140 characters may have cut the text."""
        want, posted = (head.summary(), head.summary_posted) if run is None else (run.want, run.posted)
        if want is None or want != posted:
            return True
        length = aggregate.DESCRIPTION_MAX - len("...")
        return stamped(head.version, want[1])[:length] == text[:length]

    # -- the page of a head (ADR-691) ------------------------------------------------------------------------------

    def link_of(self, head: Head) -> str | None:
        """The link to the head's task (`CiConfig.link`) with the organization's current name; None without an owner or
        without `task_url`."""
        if head.attribution is None:
            return None
        owner = head.attribution.owner
        return self.config.link(owner.task_id, owner.org_id, self.org_name)

    def page_of(self, head: Head) -> str | None:
        """The page of the head's checks on agent.dfx.swiss (`CiConfig.page`), the target URL of the statuses of the
        head's checks (`target`); None without an owner or without `task_url`."""
        if head.attribution is None:
            return None
        owner = head.attribution.owner
        return self.config.page(owner.task_id, head.run, owner.org_id, self.org_name)

    def target(self, head: Head) -> str | None:
        """The target URL of the statuses of the head's checks, per check and aggregate: the head's page (`page_of`)
        while the runner takes reports; the task's link once it answered that it does not (`reports`, an older runner
        whose page would stay empty); None without an owner or without `task_url`."""
        return self.page_of(head) if self.reports else self.link_of(head)

    @staticmethod
    def shown(head: Head, run: Run) -> str:
        """The state of a check as its page shows it: `held` while a check waits for its head's
        Review 1 comment (ADR-655, ADR-902), `superseded` when a newer head cancelled it, else its own state."""
        if head.held(run):
            return "held"
        if run.state == "cancelled" and run.reason == "superseded":
            return "superseded"
        return run.shown_state  # an end whose retry decision waits is not final yet

    async def _report(self, head: Head) -> bool:
        """Report every check of the head whose shown state the runner has not taken yet (`report`, an event
        `ci.check` of the owner's session, ADR-691); True when every check is reported. A runner that is away, and a
        final report the runner answers `not_ready` (it still ends the check), are asked again on the next tick -
        also for a head that ended meanwhile (`ending`, at most `ENDING_KEEP_S`); any other refusal is logged and not
        repeated; a runner without `report` (an older version, `unknown_op`) gets no report until the controller
        restarts. A running check is reported once more when its VM is ready (`Run.ready`), so the page gets its start.
        Nothing of this changes a check or a commit status."""
        if not self.reports or head.attribution is None:
            return True
        owner = head.attribution.owner.body()
        done = True
        place = {"repo": head.repository.repo, "number": head.number, "sha": head.sha}
        for run in head.runs:
            state = self.shown(head, run)
            seen = f"{state}+" if state == "running" and run.ready else state
            if seen == run.reported:
                continue
            try:
                await self._call(
                    "report",
                    owner=owner,
                    run=head.run,
                    head=place,
                    check=run.check.name,
                    state=state,
                    reason=run.reason,
                    check_id=run.check_id,
                    queued_at=head.queued_at,
                )
            except LinkDown:
                return False
            except LinkRefused as refused:
                if refused.code == "unknown_op":
                    self.reports = False
                    self.log("ci.report_unsupported")
                    return True
                if refused.code == NOT_READY:
                    done = False
                    continue
                self.log(f"ci.report_refused number={head.number} check={run.check.name} code={refused.code}")
            run.reported = seen
        return done

    async def _status(
        self, head: Head, context: str, state: str, description: str, link: str | None, *, basis: str = NEW
    ) -> bool:
        """Post a status of a followed head; whether GitHub took it. An older leftover on the context goes first, also
        when GitHub refuses the new status: the head posts it again on the next tick (`_post`)."""
        self._overtake(head, context, state)
        try:
            await self.github.status(
                head.repository,
                head.sha,
                state=state,
                context=context,
                description=description,
                target_url=link,
                basis=basis,
            )
        except GitHubUnavailable as error:
            if error.kind == AWAITED and basis != NEW:
                return False  # the hub's record is awaited: no failure of GitHub
            self.metrics.github["status"] += 1
            self.log(f"ci.github_failed call=status error={error.kind}")
            return False
        return True

    # -- the spool -------------------------------------------------------------------------------------------------

    def _drop_archive(self, head: Head) -> None:
        if head.archive is not None:
            with contextlib.suppress(OSError):
                head.archive.unlink()
            head.archive = None

    def sweep_spool(self) -> None:
        """Delete head archives (spool) no head holds that are older than `ARCHIVE_KEEP_S` (left by a restart), and the
        image archives an earlier version's builds left in `images` (ADR-865; this controller builds nothing)."""
        held = {head.archive for head in self.heads.values() if head.archive is not None}
        now = self.wall()
        for directory, pattern in ((self.config.spool, "*.tar.gz"), (self.config.image_dir, "*.tar")):
            with contextlib.suppress(OSError):
                for path in directory.glob(pattern):
                    with contextlib.suppress(OSError):
                        if path not in held and now - path.stat().st_mtime >= ARCHIVE_KEEP_S:
                            path.unlink()


def write_metrics(directory: Path, text: str) -> None:
    """`<directory>/agent_ci.prom`, written atomically like the runner's textfile."""
    descriptor, temporary = tempfile.mkstemp(prefix=".agent_ci.prom.", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, directory / METRICS_FILE)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


# -- the service -------------------------------------------------------------------------------------------------


async def serve(
    controller: Controller,
    *,
    stopping: asyncio.Event,
    textfile_dir: Path | None,
    tick_s: float = TICK_S,
) -> None:
    """Poll every `poll_seconds` and advance every `tick_s` until `stopping`; a tick that fails is a log line and the
    next tick tries again. The first line of each start names the commit the controller runs (`ci.started`)."""
    controller.log(f"ci.started commit={controller.metrics.commit}")
    # ADR-1051: the shared GitHub budget is reported by a task of its own; no tick waits for the runner or the hub
    reporting = None if controller.budgets is None else asyncio.create_task(controller.budgets.run(stopping))
    polled: float | None = None
    try:
        while not stopping.is_set():
            try:
                now = controller.clock()
                if polled is None or now - polled >= controller.config.poll_seconds:
                    polled = now
                    await controller.poll()
                await controller.advance()
            except Exception as error:  # the service stays; the log names the class only
                controller.log(f"ci.tick_failed error={type(error).__name__}")
            if textfile_dir is not None:
                text = controller.metrics.render(list(controller.heads.values()), controller.clock())
                with contextlib.suppress(OSError):
                    write_metrics(textfile_dir, text)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stopping.wait(), tick_s)
    finally:
        if reporting is not None:
            reporting.cancel()
            await asyncio.gather(reporting, return_exceptions=True)


def _reported_cpus(answer: Mapping[str, Any]) -> int | None:
    """The cores a runner's answer to `check` or `build` names for the VM it starts (`ci.area`), None from a runner
    that does not name them."""
    cpus = answer.get("cpus")
    return cpus if isinstance(cpus, int) and not isinstance(cpus, bool) and cpus > 0 else None


def _owner_of(repository: Repository) -> dict[str, str]:
    return {
        "org_id": repository.org_id,
        "wg_id": repository.wg_id,
        "task_id": repository.task_id,
        "session_id": repository.session_id,
    }


async def setup(
    config: CiConfig,
    config_path: Path,
    link: Link,
    line: Callable[[str], None],
    api: Any = None,
    *,
    name: str | None = None,
) -> int:
    """`agent-ci setup [--name <app name>]` (`setup.py`): create the app in the first repository's organisation,
    install it in every organisation of the configuration and write client ID and installation IDs into the
    configuration."""
    from agent_runner.ci.setup import AppApi, AppSetup, RunnerBrowser, SetupFailed, update_config  # noqa: PLC0415

    flow = AppSetup(
        RunnerBrowser(link, _owner_of(config.repositories[0])),
        api or AppApi(config.api_url),
        config.key_file,
        line,
    )
    organisations = config.organisations
    try:
        app = await flow.create(organisations[0], public=len(organisations) > 1, name=name)
        installations = await flow.install(app, organisations)
    except (SetupFailed, LinkDown, LinkRefused) as error:
        line(f"ci.setup failed code={getattr(error, 'code', type(error).__name__)}")
        return 1
    update_config(config_path, app, installations)
    line("ci.setup done")
    return 0


async def operator_setup(
    config: CiConfig,
    config_path: Path,
    args: argparse.Namespace,
    line: Callable[[str], None],
    read: Callable[[], str],
    *,
    api: Any = None,
) -> int:
    """`agent-ci setup manifest|convert|finish` (`setup.py`, "By the operator"): the app made by the operator without
    the platform browser."""
    from agent_runner.ci.setup import AppApi, SetupFailed, begin, convert, finish  # noqa: PLC0415

    client = api or AppApi(config.api_url)
    organisations = config.organisations
    try:
        if args.step == "manifest":
            begin(organisations, config_path, args.org or organisations[0], line, form=args.form, name=args.name)
        elif args.step == "convert":
            await convert(organisations, config_path, config.key_file, read(), line=line, api=client)
        else:
            await finish(organisations, config.client_id, config_path, config.key_file, line=line, api=client)
            line("ci.setup done")
    except (SetupFailed, OSError) as error:
        line(f"ci.setup failed code={getattr(error, 'code', type(error).__name__)}")
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    from agent_runner.ci.install import ACCOUNT, BASE, PROGRAM_DIR, RUNNER_ACCOUNT  # noqa: PLC0415
    from agent_runner.ci.setup import APP_NAME  # noqa: PLC0415

    parser = argparse.ArgumentParser(prog="agent-ci")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, default=None)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="the controller service (default; launchd starts it)")
    setup_parser = commands.add_parser("setup", help="create and install the GitHub App")
    setup_parser.add_argument("step", nargs="?", choices=("manifest", "convert", "finish"), default=None)
    setup_parser.add_argument("--org", default=None)
    setup_parser.add_argument("--form", type=Path, default=None)
    setup_parser.add_argument("--name", default=None, help=f'the app\'s name (default "{APP_NAME}")')
    install_parser = commands.add_parser("install", help="install the controller on this pool device (root)")
    install_parser.add_argument("--repository", action="append", default=[])
    install_parser.add_argument("--task-url", default=None)
    install_parser.add_argument("--poll-seconds", type=int, default=None)
    install_parser.add_argument("--account", default=ACCOUNT)
    install_parser.add_argument("--runner-account", default=RUNNER_ACCOUNT)
    install_parser.add_argument("--runner-home", type=Path, default=None)
    install_parser.add_argument("--base", type=Path, default=BASE)
    program = install_parser.add_mutually_exclusive_group()
    program.add_argument("--program", type=Path, default=None)
    program.add_argument("--source", default=None)
    install_parser.add_argument("--python", type=Path, default=None)
    install_parser.add_argument("--program-dir", type=Path, default=PROGRAM_DIR)
    install_parser.add_argument("--start", action="store_true")
    install_parser.add_argument("--dry-run", action="store_true")
    uninstall_parser = commands.add_parser("uninstall", help="remove what install created (root)")
    uninstall_parser.add_argument("--base", type=Path, default=BASE)
    uninstall_parser.add_argument("--purge", action="store_true")
    uninstall_parser.add_argument("--dry-run", action="store_true")
    registry_parser = commands.add_parser("registry", help="refused: the registry token is a central record")
    registry_parser.add_argument("action", choices=("set",))
    registry_parser.add_argument("--host", default=None)
    registry_parser.add_argument("--username", default=None)
    return parser


def _install(args: argparse.Namespace, line: Callable[[str], None], host: Any) -> int:
    from agent_runner.ci import install  # noqa: PLC0415

    if args.command == "uninstall":
        return install.uninstall(args.base, args.config, line, purge=args.purge, dry_run=args.dry_run, host=host)
    try:
        repositories = tuple(install.repository_option(text) for text in args.repository)
    except install.InstallFailed as error:
        line(f"agent-ci install failed: {error.code} {error.detail}")
        return 2
    options = install.Options(
        config=args.config,
        program=None if args.program is None else (str(args.program.absolute()),),
        source=args.source,
        python=args.python,
        program_dir=args.program_dir,
        repositories=repositories,
        task_url=args.task_url,
        poll_seconds=args.poll_seconds,
        account=args.account,
        runner_account=args.runner_account,
        runner_home=args.runner_home,
        base=args.base,
        textfile_dir=args.textfile_dir,
        start=args.start,
        dry_run=args.dry_run,
    )
    return install.install(options, line, host)


def main(  # noqa: PLR0911 - one return per command
    argv: Sequence[str] | None = None,
    *,
    run: Callable[[Coroutine[Any, Any, Any]], Any] = asyncio.run,
    host: Any = None,
    read: Callable[[], str] | None = None,
) -> int:
    """`agent-ci --config <file> [--textfile-dir <dir>]`: the controller service (launchd starts it);
    `agent-ci --config <file> setup [manifest|convert|finish]`: create and install the GitHub App (`setup`, or the
    operator's steps `operator_setup`); `install` / `uninstall`: the controller on this pool device (`install.py`);
    `registry set` is refused (`install.BUILD_RULE_CENTRAL`): the registry token is a central record of the central
    executor (ADR-538 section 4c point 8, rule E-78). A configuration that still names build rules or registries
    starts with the warning `ci.build_rules_ignored` and builds nothing (`repos.CiConfig.builds_ignored`).
    `python -m agent_runner.ci.controller` is the same program without the console script `agent-ci`."""
    from agent_runner.ci.budgets import Budgets  # noqa: PLC0415 - the service only
    from agent_runner.ci.check_runs import FILE, Book  # noqa: PLC0415 - the service only
    from agent_runner.ci.github import AppGitHub  # noqa: PLC0415 - the service only
    from agent_runner.ci.link import RunnerLink  # noqa: PLC0415
    from agent_runner.ci.repos import ConfigError, load  # noqa: PLC0415

    args = _parser().parse_args(argv)

    def line(text: str) -> None:
        print(text, flush=True)

    if args.command in ("install", "uninstall"):
        return _install(args, line, host)
    from agent_runner.ci.install import BUILD_RULE_CENTRAL, BUILD_RULE_HINT  # noqa: PLC0415

    if args.command == "registry":
        line(f"agent-ci registry set refused: {BUILD_RULE_CENTRAL} ({BUILD_RULE_HINT})")
        return 1
    try:
        config = load(args.config)
    except ConfigError as error:
        print(f"agent-ci: {error}", flush=True)
        return 2
    for warning in config.warnings:  # an older configuration's size names (`repos.py`): it keeps running
        line(f"agent-ci: warning: configuration {warning}")
    if config.builds_ignored:  # an older configuration's build rules and registries: nothing is built here
        line(f"ci.build_rules_ignored ({BUILD_RULE_HINT})")

    if args.command == "setup" and args.step is not None:
        return int(run(operator_setup(config, args.config, args, line, read or sys.stdin.read)))
    if args.command == "setup":
        return int(run(setup(config, args.config, RunnerLink(config.socket), line, name=args.name)))
    if not config.ready:
        line("agent-ci: the GitHub App is not set up; run `agent-ci --config <file> setup` first")
        return 2

    rlimits.bound_ci(line)  # ADR-2020 L2 and L3: the service bounds its account's processes and its own files
    github = AppGitHub(config, config.key_file.read_bytes, runs=Book.at(config.spool / FILE, line), log=line)
    controller = Controller(
        config,
        RunnerLink(config.socket),
        github,
        line,
        metrics=Metrics(commit=running_commit(), requests=github.meter),
        app=github.app_slug,
        commands=github.orders,
        runs=github,
    )
    github.failed = lambda call: controller.metrics.github.update([call])
    github.reports = controller.mirrored
    controller.migrations = MigrationGate(github, line, failed=lambda call: controller.metrics.github.update([call]))
    controller.budgets = Budgets(github, controller.link, line)

    async def service() -> None:
        stopping = asyncio.Event()
        loop = asyncio.get_running_loop()
        for name in ("SIGTERM", "SIGINT"):
            import signal  # noqa: PLC0415

            loop.add_signal_handler(getattr(signal, name), stopping.set)
        await serve(controller, stopping=stopping, textfile_dir=args.textfile_dir)

    run(service())
    return 0


if __name__ == "__main__":
    sys.exit(main())
