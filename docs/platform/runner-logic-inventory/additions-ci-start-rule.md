# Runner logic inventory: additions for the CI start rule (#889, #895, #900)

The CI start rule of [ADR-889](../adr/889-one-ci-start-rule.md) and its follow-ups #895 and #900 put new decisions
into the CI controller (`agent-ci`, a device program of ADR-820 section 1) without an item of this inventory: the
post-merge reviews of #889 and #895 named them under `REVIEW.md` "A device decides nothing (E-76)".
ADR-889 places the
start rule in the controller for now; every item below has the verdict "moves".
EE-01 to EE-04 belong to WP-20, whose
central side holds the open heads and hands a device single jobs; EE-05, the merge gate's reading of the heavy checks
(post-merge Review 2 of #895), belongs to WP-29 with the other items of `merge.py`.
None of the names below has the shape the guard's scan flags, so
no allow-list of `tests/platform/runner_decisions/` changes.
Line numbers refer to `develop` bc19cef with the change
of the pull request that added this file.

## Modules

`src/agent_runner/ci/controller.py` | EE-01, EE-02, EE-03, EE-04
`src/agent_runner/ci/definition.py` | EE-02
`src/agent_runner/ci/github.py` | EE-03
`src/agent_runner/ci/area.py` | EE-04
`src/agent_runner/github/merge.py` | EE-05

## Items

### EE-01  The controller decides from a pull request's draft state and labels whether its light checks run, and stops them
- where: `src/agent_runner/ci/controller.py` `light_allowed` (316), `CI_LABEL` (304), `PAUSED` (307), `Head.light`, `Head.held` (475), `Head.paused` (480), `Head.unstarted` (499), `Head.summary` (505), `Controller._followed` (1610), `Controller._pause` (1630)
- names: `agent_runner.ci.controller:light_allowed`, `agent_runner.ci.controller:Head.paused`, `agent_runner.ci.controller:Head.unstarted`, `agent_runner.ci.controller:Controller._pause`
- kind: admit, policy-check
- decides: that a head's light checks may start only while its pull request is no draft or carries the label `ci` (compared without case); that a running light check no command ordered is cancelled `stopped` in the runner and queued again, paused, when its pull request becomes such a draft again, and starts under a new key (`Run.attempt`) once the label or ready for review comes back;
  that every check, light ones included, waits for the head's Review 1 comment (`Head.held`, ADR-902, extending MQ-07); and that `agent/ci` stays `pending` while a light check of the definition has no run, so its `success` stands for every light check (post-merge Review 2 of #889).
  The hub's answer about the review records narrows this item: a clean Review 1 record of exactly the head that the hub names starts the light checks of a draft without the label too (`Controller._recorded`, #3061); it moves with WP-20 like the rest of the item.
  An admin's start past the review rule narrows it as well: the hub decides it and the controller only lifts the hold for one key of each check it names, once, at that head and definition, for the workgroup that bears the run (`Controller.past_review`, `Exemption`, `Controller._spend`, ADR-4463).
  It also decides that such a start ends once its pull request closed or got another head, once the controller restarted, or once the hub refused it (`Controller._revoke`, `StartIntent`), and that a start of ADR-4463 waits until the poll follows its head by itself (`Controller._start_lacks`, KONZEPT E-93); both move with WP-20.
- inputs: GitHub's `draft` and label names of the pull request at each poll, the base's definition, the runs of the head.
- hub knows today: nothing of it; it sees the audit rows `accepted` and `ended` (`cancelled`, `stopped`) and the `ci.check` reports.
- two devices differ: a device with a controller of another version, or one that polled before a label change, starts, stops or holds the light checks of the same head differently and posts another `agent/ci`; the merge gate (GA-48) and the guard's ready rule read those statuses.
- verdict: moves
- why: which work a head may run is the admission of CI work: the hub holds the open heads (WP-20) and the pull request's state, and hands the device the single check to run or to stop.
- adr538: none
- risk: high

### EE-02  The device decides which checks of a definition are heavy and which a head runs
- where: `src/agent_runner/ci/definition.py` `LIGHT, HEAVY` (50), `Check.kind` (68), `Check.heavy` (76), `_check` (98-101); `src/agent_runner/ci/controller.py` `ALL_HEAVY` (309), `posts_check` (322), `Controller._grow` (1711), `Controller._grow_runs` (1734)
- names: `agent_runner.ci.definition:Check.heavy`, `agent_runner.ci.controller:posts_check`, `agent_runner.ci.controller:Controller._grow`, `agent_runner.ci.controller:Controller._grow_runs`
- kind: admit, policy-check, fallback
- decides: that a check without `kind` is heavy (the fallback of ADR-889); that a head queues its light checks by itself (EE-01) and a heavy check only when a person's command named it or named no check (`ALL_HEAVY`); that a check that already has a run on the head is not queued again, and a command marks an open run ordered;
  and that a heavy check posts its own `agent/<name>` in every setting of the repository's `statuses` (`posts_check`), which the merge gate reads (`merge.ran_of`).
  ADR-1929 widens this item, without a new one: the head of a release pull request `staging` -> `main` that is no draft or carries the label `ci` queues every heavy check by itself, once per head (`controller.py` `RELEASE_HEAVY`, `Head.release_heavy`, `Controller._accept`, `Controller._grow_runs`); it moves with WP-20 like the rest of the item.
  The entry of `DFXswiss/agent` never names that rule (ADR-2559), so the item acts only for other repositories.
- inputs: the base's `.agent/ci.json`, the head's runs, the pending commands (EE-03).
- hub knows today: the audit rows of the checks that started; not the kinds nor why a check did not start.
- two devices differ: a controller of another version reads a definition without `kind` otherwise, or queues a heavy check on its own, and the head runs other checks and gets other statuses.
- verdict: moves
- why: which checks a head runs is admission and policy; the hub reads the definition with the head it holds (WP-20) and hands the device only the checks it decided.
- adr538: none
- risk: high

### EE-03  The controller decides which comments start checks, who may give them and which are applied again after a restart
- where: `src/agent_runner/ci/github.py` `COMMAND` (149), `WRITE` (152), `ORDER_PAGE` (147), `order_of` (219), `AppGitHub.orders` (667);
  `src/agent_runner/ci/controller.py` `ORDERS_SEEN_MAX` (311), `Controller.seen` (958), `Controller.dropped` (961), `Controller.handled` (972), `Controller.pending` (976), `Controller._load_commands` (1165), `Controller._orders` (1398), `Controller._reconcile` (1448), `Controller._forget` (1469), `Controller._seed` (1476), `Controller._take_orders` (1490)
- names: `agent_runner.ci.github:order_of`, `agent_runner.ci.github:AppGitHub.orders`, `agent_runner.ci.controller:Controller._orders`, `agent_runner.ci.controller:Controller._reconcile`, `agent_runner.ci.controller:Controller._forget`, `agent_runner.ci.controller:Controller._seed`
- kind: admit, policy-check, local-state, threshold
- decides: that a line `/agent-ci run <head sha> [<check> ...]` among the newest 100 comments of the repository starts checks, only from a person's account (`user.type` `User`) whose collaborator permission is `admin`, `maintain` or `write` (the set of the A38 guard's `collaborator_has_write`);
  that a command for another head waits until that head is current (`dropped`: logged once, read again every poll); that a command is applied once (`seen` in memory, `handled` in the ledger, `pending` until its checks are added, all read back by `_load_commands`);
  that the ledger keeps every handled command while the read still returns it, forgets it once a complete read no longer does, and that the first complete read after a ledger without `orders` marks every command handled without applying it (seeding); and that at most 10 000 handled commands are remembered.
- inputs: GitHub's comments and collaborator permissions, the open pull requests, the controller's ledger on the device.
- hub knows today: nothing of the commands; a heavy check that ran shows only as its audit rows.
- two devices differ: two controllers, or one before and after a restart with another ledger, apply the same comment a different number of times, so a heavy check runs twice or not at all; the permission is read by each device at its own time.
- verdict: moves
- why: who may start work and whether a command was handled are central facts: the hub records the command once (with its person) and hands the device the check, so no device ledger decides a replay.
- adr538: none
- risk: high

### EE-04  A restarted controller decides from its own ledger which heads it follows again and how their checks continue
- where: `src/agent_runner/ci/controller.py` `Controller._entry` (1186), `Controller._settle` (1243), `Controller._resume` (1273), `Controller._orphaned` (1597), `Controller._adopt` (1723), `Orphan.live`; `src/agent_runner/ci/area.py` `NOT_JOINED`, `Area._check`
- names: `agent_runner.ci.controller:Controller._orphaned`, `agent_runner.ci.controller:Controller._settle`, `agent_runner.ci.controller:Controller._resume`, `agent_runner.ci.controller:Controller._adopt`, `agent_runner.ci.area:NOT_JOINED`
- kind: local-state, admit, retry-policy
- decides: that a draft without the label `ci` is followed again after a restart only when the ledger names an open check of exactly its head that was started or ordered; that an orphan of a closed, newer, refused or redefined head ends (its checks cancelled, its statuses `error`), one with paused light checks only waits;
  that a queued check comes back queued, a started one is followed under its check ID, with its stop count and order; and that the runner joins a check of the same key unless the controller cancelled it `superseded` or `stopped`, so a stopped attempt never answers for a later one (post-merge Review 1 of #895).
- inputs: the ledger `open-heads.json` on the device, the open pull requests, the runner's checks of the last `KEEP_S`.
- hub knows today: the audit rows and reports of the checks; not the ledger.
- two devices differ: a controller that lost or never had the ledger starts other checks again or leaves statuses `pending`, and a runner of another version joins a stopped check and turns a passed check into an error.
- verdict: moves
- why: the open heads and their checks are state the hub holds in WP-20; a device that restarts asks for its jobs instead of rebuilding the decision from a local file.
- adr538: none
- risk: medium

### EE-05  The merge gate decides from the statuses on the head which heavy checks are required
- where: `src/agent_runner/github/merge.py` `ran_of` (383), `failed_earlier` (513), `_decide` (318-322)
- names: `agent_runner.github.merge:ran_of`, `agent_runner.github.merge:failed_earlier`
- kind: admit, policy-check
- decides: that a heavy check of the base's definition is required for the merge only when the app posted a status of it for the head under the current digest (`ran_of`), or when its newest result under an earlier digest is `failure` (`failed_earlier`: a changed definition does not make the head pass, so it stays required until it passes under the current one);
  a later `pending` or `error` (queued, superseded, stopped, cancelled) is no result and neither hides nor is that failure.
- inputs: the head's commit statuses and check runs of the app, the base's `.agent/ci.json` and its digest.
- hub knows today: nothing of it; it is part of the device's merge gate (GA-48).
- two devices differ: a device of another version, or one that reads the statuses before an earlier failure is posted, requires other heavy checks and merges a head another device refuses.
- verdict: moves
- why: which checks a merge requires is the merge criterion the hub holds with WP-29 (GA-47, GA-48); the device reads the statuses and reports them.
- adr538: none
- risk: high
