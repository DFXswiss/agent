# Runner logic inventory: CI, model access and quota

## Modules

- `src/agent_runner/ci/__init__.py` | none - docstring only
- `src/agent_runner/ci/aggregate.py` | MQ-11
- `src/agent_runner/ci/area.py` | MQ-04, MQ-07, MQ-08, MQ-09, MQ-10, MQ-15, MQ-16, MQ-17
- `src/agent_runner/ci/attribution.py` | MQ-03
- `src/agent_runner/ci/bounds.py` | MQ-05
- `src/agent_runner/ci/controller.py` | DW-01, MQ-01, MQ-03, MQ-05, MQ-06, MQ-07, MQ-08, MQ-09, MQ-11, MQ-12, MQ-13, MQ-18
- `src/agent_runner/ci/definition.py` | MQ-06
- `src/agent_runner/ci/github.py` | DW-01, MQ-01, MQ-07, MQ-13
- `src/agent_runner/ci/install.py` | MQ-19, MQ-20
- `src/agent_runner/ci/link.py` | none - local socket transport
- `src/agent_runner/ci/links.py` | MQ-04
- `src/agent_runner/ci/migrations.py` | MQ-14
- `src/agent_runner/ci/repos.py` | MQ-01, MQ-02
- `src/agent_runner/ci/setup.py` | MQ-17
- `src/agent_runner/ci/tasks.py` | MQ-15, MQ-16
- `src/agent_runner/model/__init__.py` | none - empty file
- `src/agent_runner/model/access.py` | DV-01, DV-02, DV-03, MQ-21, MQ-22, MQ-23, MQ-27, MQ-30, MQ-33, MQ-38, MQ-40, MQ-43, MQ-44
- `src/agent_runner/model/catalog.py` | MQ-30, MQ-31
- `src/agent_runner/model/dfxkey.py` | MQ-41
- `src/agent_runner/model/exhaustion.py` | MQ-28, MQ-48
- `src/agent_runner/model/fallback.py` | MQ-34, MQ-35, MQ-36
- `src/agent_runner/model/gateways.py` | DV-03, MQ-29, MQ-38, MQ-39, MQ-40, MQ-51
- `src/agent_runner/model/hosted.py` | MQ-42
- `src/agent_runner/model/journal.py` | none - handler registration only
- `src/agent_runner/model/limits.py` | MQ-23, MQ-28, MQ-29, MQ-32
- `src/agent_runner/model/merge.py` | MQ-45
- `src/agent_runner/model/operator.py` | MQ-24, MQ-25, MQ-26, MQ-27
- `src/agent_runner/model/pauses.py` | MQ-33, MQ-34
- `src/agent_runner/model/policy.py` | MQ-22, MQ-44
- `src/agent_runner/model/provision.py` | MQ-23, MQ-30, MQ-40
- `src/agent_runner/model/reconcile.py` | MQ-34, MQ-38
- `src/agent_runner/model/retry.py` | AD-01, MQ-35, MQ-37
- `src/agent_runner/model/revocation.py` | MQ-32, MQ-36
- `src/agent_runner/model/selection.py` | MQ-21, MQ-30
- `src/agent_runner/model/served.py` | MQ-46
- `src/agent_runner/model/session_request.py` | MQ-33
- `src/agent_runner/model/session_state.py` | MQ-37
- `src/agent_runner/model/tasks.py` | MQ-34, MQ-37, MQ-38
- `src/agent_runner/model/uncounted.py` | MQ-40
- `src/agent_runner/model/usage.py` | DV-03, MQ-31, MQ-46
- `src/agent_runner/quota/__init__.py` | none - empty file
- `src/agent_runner/quota/account.py` | none - measuring and hashing
- `src/agent_runner/quota/further.py` | MQ-47, MQ-49, MQ-50, MQ-51, MQ-52
- `src/agent_runner/quota/need.py` | MQ-49
- `src/agent_runner/quota/openrouter.py` | MQ-47
- `src/agent_runner/quota/own_logins.py` | MQ-50
- `src/agent_runner/quota/parsers.py` | none - parsing only
- `src/agent_runner/quota/reader.py` | MQ-47
- `src/agent_runner/quota/refusals.py` | MQ-49, MQ-51
- `src/agent_runner/quota/renewal.py` | MQ-47, MQ-51
- `src/agent_runner/quota/subscription.py` | MQ-28, MQ-47, MQ-49, MQ-50, MQ-51
- `src/agent_runner/quota/tasks.py` | MQ-47

## Items

### MQ-01  The CI controller polls GitHub and drives every check on its own clock
- where: `src/agent_runner/ci/controller.py` `serve` (1069), `Controller.poll` (503), `Controller.advance` (755); `src/agent_runner/ci/repos.py` `parse` (245); `src/agent_runner/ci/github.py` `open_pulls_query` (379), `AppGitHub.open_pulls` (513)
- names: `agent_runner.ci.controller:serve`, `agent_runner.ci.controller:Controller.poll`, `agent_runner.ci.controller:Controller.advance`, `agent_runner.ci.controller:TICK_S`, `agent_runner.ci.repos:POLL_DEFAULT`, `agent_runner.ci.repos:POLL_MIN`, `agent_runner.ci.repos:POLL_MAX`, `agent_runner.ci.github:AppGitHub.open_pulls`, `agent_runner.ci.github:open_pulls_query`
- kind: schedule, threshold, local-state, fallback
- decides: when the open pull requests are read (every `poll_seconds` of the device's file, at most 10 pages) and when queued checks are advanced (every 10 s);
  and that the list is read with one GraphQL query per hundred (`query CiOpenPulls`, ADR-1052 section 5), with REST's pages as the fallback when the query cannot answer or the `graphql` budget is used up (`GitHubClient.graphql_try`: no wait for it, ADR-1052 section 6).
- inputs: the controller's configuration file, its own monotonic clock, GitHub's answers.
- hub knows today: nothing of the schedule; only the outcome as audit rows `ci.job` and sealed `ci.check` events.
- two devices differ: two pool devices with the same repository both poll and both run the checks; different `poll_seconds` give different reaction times; all followed heads are memory only, so a restart re-accepts every head with a new run ID.
- verdict: moves
- why: the central side should hold the list of open heads and hand the device single CI jobs to run; the device then polls nothing.
- adr538: P4 (GitHub calls of the CI controller; the device gets "open jobs, definitions and head archives as data")
- risk: medium

### MQ-02  Which repositories are served, under which fixed task, size, status mode and release rules
- where: `src/agent_runner/ci/repos.py` `Repository` (98), `CiConfig` (136), `_repository` (182), `releases_of` (213); `src/agent_runner/ci/install.py` `repository_option` (480), `configuration` (641)
- names: `agent_runner.ci.repos:CiConfig`, `agent_runner.ci.repos:Repository`, `agent_runner.ci.repos:Repository.release`, `agent_runner.ci.repos:STATUS_DEFAULT`, `agent_runner.ci.repos:STATUS_MODES`, `agent_runner.ci.repos:SIZES`, `agent_runner.ci.install:repository_option`
- kind: local-state, choose, policy-check
- decides: the set of repositories with CI, the task and session that are billed for release checks, the default VM size, which commit statuses are written, and which branch pairs are release rules.
- inputs: a JSON file of the controller's account written by the operator's `agent-ci install --repository ...`.
- hub knows today: only `fixed_tasks` of the workgroup settings (used for the browser steps); none of the rest.
- two devices differ: one device serves a repository the other does not; different release rules mean a head is exempt from the Review 1 hold on one device only; different `statuses` write different contexts.
- verdict: moves
- why: these are workgroup or organization settings; the central side should send them with each job.
- adr538: none (P4 still leaves "client ID and installation IDs as configuration" on the device and says nothing about the repository list)
- risk: high

### MQ-03  Whether a pull request head is checked at all (attribution, release rule, refusal)
- where: `src/agent_runner/ci/attribution.py` `attribute` (57), `release_attribution` (68); `src/agent_runner/ci/controller.py` `Controller._pull` (633), `Controller._accept` (691)
- names: `agent_runner.ci.attribution:attribute`, `agent_runner.ci.attribution:release_attribution`, `agent_runner.ci.attribution:REASONS`, `agent_runner.ci.controller:Controller._pull`, `agent_runner.ci.controller:Controller.refused`, `agent_runner.ci.controller:RunnerPulls.find`
- kind: admit, policy-check, local-state
- decides: a head runs only when a platform session created the pull request or a release rule names it; otherwise it is refused and remembered in memory.
- inputs: device configuration, the runner's own `runner.operation` rows, hub links (MQ-04), GitHub's repository IDs and branch names.
- hub knows today: the outcome as audit `ci.job` `accepted`/`refused` with an opaque target (MQ-18); it cannot tell which pull request.
- two devices differ: a head refused on one device (no local record, link not readable) is accepted on another; a refused head is audited again after every controller restart.
- verdict: moves
- why: the party that holds the pull-request links and the settings should decide and send only accepted jobs.
- adr538: P7 (the CI area's reads of the links, with D-538-3) and P4
- risk: high

### MQ-04  Who owns a pull request: local record first, else the first usable hub link
- where: `src/agent_runner/ci/area.py` `Area.pull` (318); `src/agent_runner/ci/links.py` `HubPulls.find` (123), `HubPulls._owner` (99)
- names: `agent_runner.ci.area:Area.pull`, `agent_runner.ci.links:HubPulls.find`, `agent_runner.ci.links:HubPulls._owner`, `agent_runner.ci.links:HubPulls._keys`
- kind: choose, rank, fallback
- decides: the task, workgroup and session that bear the checks' runtime: the newest local `github.create_pull_request` row, else the first link in the order of the device's assignments and key epochs whose session the hub names as the creator, or of whom neither the hub's rows nor a mark say that it adopted the pull request or only worked on it.
- inputs: `runner.operation`, the device's workgroup assignments and scope keys, the hub's link rows with `opened_as`.
- hub knows today: it stores the link rows (`src/agent_hub/contexts/routes.py`) and how each link's session came to the pull request, but cannot compute a tag or open a body.
- two devices differ: a device with a local row prefers it over the hub link; devices assigned to different workgroups or holding different epochs find different owners or none, so runtime is billed to different tasks.
- verdict: moves
- why: the central executor, which holds the workgroup keys and runs `github.create_pull_request` from P4, should name the owner once.
- adr538: P7 (D-538-3 option a)
- risk: high

### MQ-05  How long a missing link may come late
- where: `src/agent_runner/ci/bounds.py` (6); `src/agent_runner/ci/controller.py` `Controller._link_may_come` (676)
- names: `agent_runner.ci.bounds:LINK_WAIT_S`, `agent_runner.ci.controller:Controller._link_may_come`, `agent_runner.ci.controller:Controller.unattributed`
- kind: threshold, measure-decide
- decides: a pull request without owner is asked again for 1800 s after GitHub's `created_at`, then refused.
- inputs: the device's wall clock against GitHub's time.
- hub knows today: nothing.
- two devices differ: a device with a skewed clock refuses early or never.
- verdict: removed
- why: once the central side attributes pull requests there is no race between a device's link registration and another device's lookup.
- adr538: P7
- risk: low

### MQ-06  Validity, defaults and limits of `.agent/ci.json`
- where: `src/agent_runner/ci/definition.py` `parse` (103), `_check` (62); `src/agent_runner/ci/area.py` `spec_of` (203)
- names: `agent_runner.ci.definition:parse`, `agent_runner.ci.definition:_check`, `agent_runner.ci.definition:TIMEOUT_DEFAULT`, `agent_runner.ci.definition:TIMEOUT_MIN`, `agent_runner.ci.definition:TIMEOUT_MAX`, `agent_runner.ci.definition:MAX_CHECKS`, `agent_runner.ci.definition:MAX_BYTES`, `agent_runner.ci.definition:RESERVED`, `agent_runner.ci.definition:version_of`
- kind: policy-check, fallback, threshold
- decides: which definition is accepted, the default size (the repository's device setting) and timeout (3600 s), and the digest that stamps every status.
- inputs: the base branch's file, the device's repository size.
- hub knows today: nothing; the merge gate (runner, `agent_runner.github.merge`) re-reads the file itself.
- two devices differ: controller versions with other limits accept or reject the same file; a different default size changes cost.
- verdict: moves
- why: the central side should parse once and send each check with its size and timeout as parameters; the area's re-check of the parameters (`spec_of`) stays as a formal check.
- adr538: P4
- risk: medium

### MQ-07  Holding checks until the Review 1 comment exists
- where: `src/agent_runner/ci/controller.py` `Controller._reviewed` (788), `Controller.advance` (772-784); `src/agent_runner/ci/github.py` `AppGitHub.first_review` (330), `_block_ok` (120); `src/agent_runner/ci/area.py` `Area.review` (345)
- names: `agent_runner.ci.controller:Controller._reviewed`, `agent_runner.ci.controller:HELD`, `agent_runner.ci.github:AppGitHub.first_review`, `agent_runner.ci.github:_block_ok`, `agent_runner.ci.github:COMMENT_PAGES`, `agent_runner.ci.area:Area.review`
- kind: admit, policy-check, fallback, schedule
- decides: a head's checks start only after the defect-free first-run Review 1 comment of that head: the runner's own record first, else GitHub's comments at most once per `poll_seconds`; a release-rule head is exempt.
- inputs: the runner's `github.comment` records, GitHub comments (at most 1000), the A38 guard's `check_comment`, device configuration.
- hub knows today: nothing found in `src/agent_hub` for the CI hold (not searched exhaustively).
- two devices differ: a comment posted on another device is seen up to one poll later; a different A38 version or release rule releases or holds differently, so a full suite runs too early (cost) or never.
- verdict: moves
- why: the central executor answers "reviewed" (it runs `github.comment` from P4) and releases the job.
- adr538: P7 (the `review` answer for the CI controller) and P4 (the GitHub read)
- risk: high

### MQ-08  When a queued check starts: local capacity and local queue order
- where: `src/agent_runner/ci/controller.py` `Controller._start` (814), `Controller.advance` (770-784); `src/agent_runner/ci/area.py` `Area.capacity` (352), `Area._run` (439)
- names: `agent_runner.ci.controller:Controller._start`, `agent_runner.ci.area:Area.capacity`, `agent_runner.ci.area:Area._run`
- kind: admit, schedule, measure-decide, elect
- decides: a check starts when `WorkVms.can_start(size, kind=CI)` says a CI VM fits now, in the insertion order of the controller's heads and their checks; always on the device where the controller is installed.
- inputs: the device's own admission state, the in-memory order of heads.
- hub knows today: the device's reported capacity (`src/agent_hub/scheduler/load.py`), not the CI queue, not that a CI VM is about to take room.
- two devices differ: CI takes capacity the hub's scheduler counts as free for sessions; a second pool device with free room is never used; queue order differs after a restart.
- verdict: moves
- why: the hub should place a CI job like any VM order and choose the device; the device only answers its measured capacity and runs what is ordered.
- adr538: none
- risk: high

### MQ-09  Joining, keeping and losing checks
- where: `src/agent_runner/ci/area.py` `Area.check` (386-413), `Area._prune` (371); `src/agent_runner/ci/controller.py` `Controller._follow` (852)
- names: `agent_runner.ci.area:Area.check`, `agent_runner.ci.area:KEEP_S`, `agent_runner.ci.area:Area.checks`, `agent_runner.ci.controller:Controller._follow`
- kind: local-state, retry-policy
- decides: a second request with the same key joins a check for 3600 s unless it was superseded; after a runner restart the next runner takes every check up, and one that did not outlive it ends `error runner_restarted`; a light check runs again only by the hub's `ci_retry` schedule, a rerun or a person's new command, a heavy one never (ADR-4552).
- inputs: memory of the area.
- hub knows today: the outcome only.
- two devices differ: not shared at all; a reboot of one device loses its running CI work, a restart of its runner does not.
- verdict: moves
- why: the job record belongs to the central side, which can order the job again (decision D-14: the next runner takes the check up).
- adr538: none
- risk: medium

### MQ-10  Ending a check: deadline on the host clock, credit stop, VM loss
- where: `src/agent_runner/ci/area.py` `Area._execute` (463-525), `Area._finish` (553)
- names: `agent_runner.ci.area:Area._execute`, `agent_runner.ci.area:Area._finish`, `agent_runner.ci.area:POLL_S`, `agent_runner.ci.area:CAPTURE_TIMEOUT`
- kind: threshold, measure-decide
- decides: kills the job when `timeout_seconds` passed, when the organization's credit is exhausted or on cancel; maps the exit to `passed`/`failed`/`timed_out`/`cancelled`/`error`; always deletes the VM.
- inputs: the timeout it was sent, `deps.exhausted(org)` from the hub's billing state, its own VM.
- hub knows today: the inputs (it sets credit state) and the outcome.
- two devices differ: little; the credit state may lag by one desired state.
- verdict: stays
- why: only the device can time and kill a job in its own VM and delete that VM; timeout and credit state are the hub's parameters.
- adr538: none
- risk: low

### MQ-11  What counts as green: status mapping and the aggregate
- where: `src/agent_runner/ci/aggregate.py` `aggregate` (39); `src/agent_runner/ci/controller.py` `STATUS_OF` (152), `describe` (387), `Controller._post` (898)
- names: `agent_runner.ci.aggregate:aggregate`, `agent_runner.ci.aggregate:FAILURE`, `agent_runner.ci.controller:STATUS_OF`, `agent_runner.ci.controller:describe`, `agent_runner.ci.controller:Controller._post`, `agent_runner.ci.definition:stamped`
- kind: policy-check
- decides: the GitHub state of each check and of `agent/ci` (fail-closed aggregate), and which of them are posted (`statuses` of MQ-02).
- inputs: check states, the definition digest, the device's `statuses` setting.
- hub knows today: nothing of the rule; the statuses are the merge gate's input.
- two devices differ: other versions or settings post other contexts or aggregate differently, and the merge gate (MQ-15) counts them.
- verdict: moves
- why: ADR-538 already says the central executor "sets the statuses"; the device reports job results only.
- adr538: P4
- risk: high

### MQ-12  Superseding, cancelling and re-posting: when a head's checks end and how long a status is retried
- where: `src/agent_runner/ci/controller.py` `Controller._pull` (636-644), `Controller._close_gone` (563), `Controller._end_head` (574), `Controller._flush` (928), `Controller._report` (978)
- names: `agent_runner.ci.controller:Controller._end_head`, `agent_runner.ci.controller:Controller._flush`, `agent_runner.ci.controller:LEFTOVER_KEEP_S`, `agent_runner.ci.controller:LEFTOVER_MAX`, `agent_runner.ci.controller:PERMANENT`, `agent_runner.ci.controller:ENDING_KEEP_S`, `agent_runner.ci.controller:Controller.reports`, `agent_runner.ci.controller:NEW_DEFINITION`
- kind: schedule, retry-policy, threshold, fallback, local-state
- decides: cancels checks when the head moved, the pull request closed or the base changed the definition; re-posts a superseded head's last status for at most 1 h / 200 entries; re-asks reports for 900 s; falls back to the task link when the runner knows no `report`.
- inputs: GitHub's list, memory.
- hub knows today: outcome events only.
- two devices differ: leftovers and endings are memory only; a restart leaves statuses `pending` for good.
- verdict: moves
- why: belongs with the status writer (MQ-11); the device only cancels a job it is told to cancel.
- adr538: P4
- risk: medium

### MQ-13  Opening release pull requests
- where: `src/agent_runner/ci/controller.py` `Controller._releases` (524), `release_title` (185), `release_body` (190); `src/agent_runner/ci/github.py` `AppGitHub.ahead` (389), `AppGitHub.open_release` (410)
- names: `agent_runner.ci.controller:Controller._releases`, `agent_runner.ci.controller:release_title`, `agent_runner.ci.controller:release_body`, `agent_runner.ci.controller:Controller.missing`, `agent_runner.ci.github:AppGitHub.open_release`
- kind: choose, schedule
- decides: opens a pull request at GitHub by itself when a release rule has none open and the head branch is ahead.
- inputs: the device's release rules, GitHub's compare.
- hub knows today: nothing (a log line on the device only).
- two devices differ: GitHub prevents exact duplicates, but different rule sets open different release pull requests; nobody central knows who opened one.
- verdict: moves
- why: an outward write decided from a device file; ADR-538 names it for the central executor.
- adr538: P4
- risk: high

### MQ-14  The migration-number status of every open pull request
- where: `src/agent_runner/ci/migrations.py` `MigrationGate.poll` (100), `MigrationGate._assess` (187), `MigrationGate._post` (240)
- names: `agent_runner.ci.migrations:MigrationGate.poll`, `agent_runner.ci.migrations:MigrationGate._assess`, `agent_runner.ci.migrations:MigrationGate._post`, `agent_runner.ci.migrations:MigrationGate.heads`
- kind: policy-check, rank, local-state
- decides: `agent/migrations` `success`/`failure` per head, including the tie-break between open pull requests (`migration_numbers.settle`, outside this group) and which pull requests are left unassessed after a failed read.
- inputs: GitHub reads, memory of what was posted.
- hub knows today: nothing here; the source of the platform's own notices on migrations was not traced.
- two devices differ: a partial read on one controller leaves a status stale that another already changed; posted state is memory only, so a restart posts everything again.
- verdict: moves
- why: one central assessment per base branch; no device involvement is needed at all (it runs nothing in a VM).
- adr538: P4
- risk: high

### MQ-15  Whether `github.merge` needs green checks, and whose statuses count
- where: `src/agent_runner/ci/tasks.py` `gated` (95), `checks_login` (101), `settings` (77); `src/agent_runner/ci/area.py` `Area.app` (358)
- names: `agent_runner.ci.tasks:gated`, `agent_runner.ci.tasks:checks_login`, `agent_runner.ci.tasks:AreaSettings.merge_gate`, `agent_runner.ci.area:Area.app_login`, `agent_runner.ci.controller:Controller.announce`
- kind: policy-check, local-state
- decides: the merge gate is on for a repository when this device's `ci/area.json` lists it (written by hand); the account whose statuses count is whatever the local controller named, kept in memory.
- inputs: a file in the runner home, a socket call of the local controller.
- hub knows today: its own declaration `agent_hub.automerge.hubfacts.MERGE_GATE` (WP-29a: the repositories whose merges by the hub's merge executor need the gate, with the account whose statuses count; empty until a reviewed change names one); the device's `merge_gate` gates only its pre-check of `github.merge`.
- two devices differ: a merge executed on a device without the entry is not gated at all; after a runner restart the gate refuses until the controller names the app again; a device without controller never has a login.
- verdict: moves
- why: a merge rule is a workgroup or repository setting of the hub, sent with the operation.
- adr538: none (P4 moves `github.merge` itself to the central executor; the gate setting is not named)
- risk: high

### MQ-16  Which device is the CI device
- where: `src/agent_runner/ci/tasks.py` `run_ci` (124), `AREA_FILE` (47); `src/agent_runner/ci/install.py` `plan_install` (1143-1155)
- names: `agent_runner.ci.tasks:run_ci`, `agent_runner.ci.tasks:settings`, `agent_runner.ci.tasks:AREA_FILE`
- kind: elect, local-state
- decides: the CI area exists on a device exactly when the operator installed the file there.
- inputs: a local file.
- hub knows today: nothing.
- two devices differ: zero, one or several CI devices, without any coordination.
- verdict: moves
- why: the hub should assign the CI role (or simply place CI jobs, MQ-08).
- adr538: none
- risk: medium

### MQ-17  `agent-ci setup`: the browser session it may drive and when it waits for a person
- where: `src/agent_runner/ci/area.py` `Area._fixed_session` (570), `Area.browser` (589); `src/agent_runner/ci/setup.py` `AppSetup._person` (267), `person_needed` (144), `manifest` (120), `stored_state` (406)
- names: `agent_runner.ci.area:Area._fixed_session`, `agent_runner.ci.area:BROWSER_TOOLS`, `agent_runner.ci.setup:person_needed`, `agent_runner.ci.setup:PERSON_WAIT_S`, `agent_runner.ci.setup:POLL_S`, `agent_runner.ci.setup:STATE_MAX_S`, `agent_runner.ci.setup:PERMISSIONS`, `agent_runner.ci.setup:manifest`
- kind: admit, threshold, policy-check
- decides: the local controller may act in the platform browser only of a fixed task's open main session; the app's permissions and visibility; 30 minutes of waiting for a person.
- inputs: verified workgroup settings, `runner.session`, page URL and title.
- hub knows today: the workgroup settings; nothing of the flow.
- two devices differ: one-time operator action per device; low effect.
- verdict: moves
- why: the key conversion and the installation reads move to the central executor; the browser steps then are ordinary operations.
- adr538: P4
- risk: low

### MQ-18  What the hub may learn of a CI job
- where: `src/agent_runner/ci/controller.py` `target_of` (375), `Controller.audit_key` (448)
- names: `agent_runner.ci.controller:target_of`, `agent_runner.ci.controller:Controller.audit_key`
- kind: local-state, policy-check
- decides: audit targets are HMACs under a random key that is new with every controller start, so the hub can neither name the pull request nor join rows across restarts or devices.
- inputs: a random in-memory key.
- hub knows today: opaque targets.
- two devices differ: the same head has different targets on every device and after every restart.
- verdict: moves
- why: unsure - it follows the blind-hub rule, but a hub that must place and gate CI jobs needs a stable job ID; the central side should issue it.
- adr538: none
- risk: low

### MQ-19  Installer choices on the device's own system
- where: `src/agent_runner/ci/install.py` `_python` (918), `_free_id` (590), `_program_steps` (966), `_prune_steps` (1031), `_bootstrap` (1192)
- names: `agent_runner.ci.install:_python`, `agent_runner.ci.install:PYTHONS`, `agent_runner.ci.install:_free_id`, `agent_runner.ci.install:FIRST_ID`, `agent_runner.ci.install:_prune_steps`, `agent_runner.ci.install:_bootstrap`, `agent_runner.ci.install:BUILD_TIMEOUT`
- kind: choose, fallback, retry-policy
- decides: the interpreter, the account ID, which program environments are kept, and the launchd reload retries.
- inputs: the device's file system, directory service and launchd.
- hub knows today: nothing.
- two devices differ: only local layout.
- verdict: stays
- why: only root on that device can create accounts, files and launchd services there; it is run once by the operator.
- adr538: none
- risk: low

### MQ-20  Which version of the CI controller runs
- where: `src/agent_runner/ci/install.py` `_source` (933), `_program_steps` (990-1028)
- names: `agent_runner.ci.install:_source`, `agent_runner.ci.install:SOURCE_URL`, `agent_runner.ci.install:Options.source`
- kind: local-state, choose
- decides: the commit or checkout the controller is built from, per device, by the operator's `--source`.
- inputs: an install option.
- hub knows today: nothing (the runner's version is reported, the controller's is not).
- two devices differ: every decision of MQ-01 to MQ-14 can differ by version without anyone seeing it.
- verdict: removed
- why: once the controller's logic is central, the device part is the runner's CI area, which updates with the runner.
- adr538: P4 (implicitly)
- risk: medium

### MQ-21  The walk: which access kind a session gets
- where: `src/agent_runner/model/access.py` `resolve` (604), `walk` (528), `_steps` (549), `plan` (272); `src/agent_runner/model/selection.py` `order` (136), `select` (150)
- names: `agent_runner.model.access:resolve`, `agent_runner.model.access:walk`, `agent_runner.model.access:_steps`, `agent_runner.model.access:plan`, `agent_runner.model.access:decide`, `agent_runner.model.access:DFX_STEPS`, `agent_runner.model.selection:order`, `agent_runner.model.selection:AUTO_ORDER`, `agent_runner.model.selection:select`
- kind: choose, rank, fallback
- decides: own subscription, own API key, operator pool or platform key, in a fixed order, taking the first that this device can serve and that is not used up.
- inputs: the hub's preference and settings, this device's credential cache, limits, pool and keys.
- hub knows today: the inputs it sent and the outcome (`model_access` in the transition); it computes the same walk for display in `src/agent_hub/models/choice.py` (`PREFERRED`, `_crossing`), explicitly "as the runner does".
- two devices differ: the same session gets another access on another device (other limits, other pool, other cache), so cost class and billing differ; the hub's list can say "available" while the device waits.
- verdict: moves
- why: one central choice per session, sent as a parameter (with ADR-538 the relay picks the access).
- adr538: P3
- risk: high

### MQ-22  Crossing from own to DFX access, and defaults when the hub sent nothing
- where: `src/agent_runner/model/access.py` `_steps` (576-588), `_offered` (467); `src/agent_runner/model/policy.py` `settings` (117), `preference` (91), `task_model` (104)
- names: `agent_runner.model.policy:Settings`, `agent_runner.model.policy:Settings.crossing`, `agent_runner.model.policy:settings`, `agent_runner.model.policy:preference`, `agent_runner.model.policy:task_model`, `agent_runner.model.access:_offered`
- kind: policy-check, fallback
- decides: a DFX access is taken only with `own_to_dfx` or the task's consent, `platform` after a used-up pool only with `operator_to_platform`; missing values default to off/on/off.
- inputs: the desired state's `sessions` entries.
- hub knows today: it owns the settings and applies the same rule in `src/agent_hub/models/choice.py` `_crossing`.
- two devices differ: a device with an older desired state crosses (billed DFX use without consent) or refuses where another would not.
- verdict: moves
- why: the hub knows settings and consent first-hand and should send the allowed accesses, including for a subagent it has just registered.
- adr538: P3
- risk: high

### MQ-23  Whether the owner has a usable own credential, and when to look again
- where: `src/agent_runner/model/access.py` `owner_opened`, `_opened` (224), `_own_step` (358), `duplicate` (505); `src/agent_runner/model/provision.py` `owner_secret`; `src/agent_runner/model/limits.py` `Limits.recheck` (111)
- names: `agent_runner.model.access:owner_opened`, `agent_runner.model.access:MISSING`, `agent_runner.model.access:UNUSABLE`, `agent_runner.model.access:_own_step`, `agent_runner.model.provision:owner_secret`, `agent_runner.model.limits:RECHECK_S`, `agent_runner.model.limits:Limits.recheck`
- kind: measure-decide, threshold, local-state
- decides: the owner "belongs to own" when a record exists; a record this device cannot open makes the access unusable for 300 s; one whose sealed use does not name its owner is refused.
- inputs: this device's credential cache and `CK`.
- hub knows today: that a record exists and the duplicates list; not whether a given device can open it.
- two devices differ: a device without the owner's `CK` waits or fails while another starts the same session at once.
- verdict: moves
- why: with the central executor as the only opener there is one answer; nothing device-specific remains.
- adr538: P3
- risk: high

### MQ-24  Which organizations may use the pool
- where: `src/agent_runner/model/operator.py` `Pool.allows` (346), `Pool.allowed` (294), `Pool._sealed` (314), `Pool._listed` (310), `Pool.former` (303), `Pool.ended` (323), `Pool.unsettled` (336), `configured` (578)
- names: `agent_runner.model.operator:Pool.allows`, `agent_runner.model.operator:Pool.allowed`, `agent_runner.model.operator:Pool._sealed`, `agent_runner.model.operator:Pool.former`, `agent_runner.model.operator:Pool.ended`, `agent_runner.model.operator:Pool.unsettled`, `agent_runner.model.operator:configured`, `agent_runner.model.operator:OPERATOR_ROLE`
- kind: admit, policy-check, local-state
- decides: an organization gets the pool by the verified platform log (until 2026-12-27 its token files else by the device's `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS`); a shared subscription by the hub's `orgs` row and the record's sealed `use`; when a release has ended.
- inputs: device settings, the verified platform log, `subscriptions.shared`, the opened record.
- hub knows today: it decides the `orgs` rows (the "one rule" of ADR-788) and shows the same in `src/agent_hub/models/choice.py` `shared_with`; it does not know the environment list.
- two devices differ: no longer (until 2026-12-27 the environment list granted the pool on one device only: a rights and cost difference).
- verdict: moves
- why: the grant is central data; the check of the sealed use against the verified log is a zero-trust check that moves with the record to the central executor.
- adr538: P3 (pool); `OPERATOR_SUBSCRIPTION_ORGS` is ignored since 2026-12-27 (section 5a)
- risk: high

### MQ-25  Which subscription of the pool a session is bound to (load estimate)
- where: `src/agent_runner/model/operator.py` `Pool.choose` (450), `Pool.load` (500), `Pool.base` (494), `Pool.measure` (517), `pick` (760), `peek` (780), `bind` (678)
- names: `agent_runner.model.operator:Pool.choose`, `agent_runner.model.operator:Pool.load`, `agent_runner.model.operator:Pool.base`, `agent_runner.model.operator:START_SHARE`, `agent_runner.model.operator:LIVE_SHARE`, `agent_runner.model.operator:Pool.measure`, `agent_runner.model.operator:pick`, `agent_runner.model.operator:peek`, `agent_runner.model.operator:bind`,
  `agent_runner.model.operator:Pool.bindings`
- kind: choose, rank, estimate, local-state
- decides: the usable entry with the lowest estimated load: last `used_percent` plus 10 points per session bound since the reading and 2 per older one, then fewest bindings, longest unused, name.
- inputs: this device's readings (until 2026-12-27 also those of its token files), this device's bindings (`runner.operator_binding`) and monotonic clock.
- hub knows today: the readings of shared records (the `operator_quota` snapshot of token files ended on 2026-12-27); it chooses nothing and does not get the bindings.
- two devices differ: each counts only its own sessions, so several devices put their new sessions on the same subscription and fill it; readings are per device.
- verdict: moves
- why: only a central chooser sees all sessions on all devices.
- adr538: P3
- risk: high

### MQ-26  Blocking and deferring pool entries from the gateway's refusals
- where: `src/agent_runner/model/operator.py` `Pool.observe` (529), `observed` (742), `keep_blocks` (647), `Pool.state` (428)
- names: `agent_runner.model.operator:Pool.observe`, `agent_runner.model.operator:observed`, `agent_runner.model.operator:DEFER_S`, `agent_runner.model.operator:GRACE_S`, `agent_runner.model.operator:LIMIT_S`, `agent_runner.model.operator:REFUSED`, `agent_runner.model.operator:keep_blocks`, `agent_runner.model.operator:Pool.blocked`, `agent_runner.model.operator:Pool.deferred`
- kind: measure-decide, threshold, local-state
- decides: `401`/`403` blocks an entry until its content changes, `429` defers it 300 s for new sessions; one session may act on one entry per 600 s; nothing within 60 s of a provisioning.
- inputs: `usage` records of an untrusted guest, memory, `runner.access_limit`.
- hub knows today: every block and limit (ADR-818); the state word per token file ended with the item `operator_quota` on 2026-12-27.
- two devices differ: one device stops using an entry, the others go on handing out the refused token.
- verdict: moves
- why: the relay sees every answer of every session centrally and can block once.
- adr538: P3
- risk: high

### MQ-27  Reading token files and refreshing stale shared entries
- where: `src/agent_runner/model/operator.py` `Pool.scan` (365), `Pool._entry` (409), `_stale` (908), `_fetch` (918), `_shared_entry` (943), `_expired` (987), `refresh_shared` (996), `ensure` (880); `src/agent_runner/model/access.py` `upstream_anthropic` (182)
- names: `agent_runner.model.operator:Pool.scan`, `agent_runner.model.operator:_stale`, `agent_runner.model.operator:_fetch`, `agent_runner.model.operator:FETCH_RETRY_S`, `agent_runner.model.operator:EXPIRY_MARGIN_S`, `agent_runner.model.operator:refresh_shared`, `agent_runner.model.operator:ensure`, `agent_runner.model.access:upstream_anthropic`,
  `agent_runner.model.access:DEFAULT_UPSTREAM_ANTHROPIC`
- kind: local-state, threshold, retry-policy, fallback
- decides: when the device's copy of a shared record is too old to hand out (60 s margin, one fetch per 60 s), and to which upstream URL the credential goes (the device's upstream setting, else the default); until 2026-12-27 also which files are tokens.
- inputs: the operator directory, the record cache, device settings.
- hub knows today: the record versions; not the files, not the upstream setting.
- two devices differ: a device with a stale copy hands out an expired token; a device with another upstream setting sends the token elsewhere.
- verdict: removed
- why: no token file, no device copy and no upstream setting exist once the relay injects the credential.
- adr538: P3, P6 (settings refused)
- risk: high

### MQ-28  Deciding that an access is used up
- where: `src/agent_runner/model/exhaustion.py` `observe` (96), `confirm` (157), `due` (194), `recheck` (201), `mark_dfx_key` (219); `src/agent_runner/model/limits.py` `apply` (303), `full_until` (259); `src/agent_runner/quota/subscription.py` `SubscriptionPoller.answer` (225, 242)
- names: `agent_runner.model.exhaustion:observe`, `agent_runner.model.exhaustion:confirm`, `agent_runner.model.exhaustion:due`, `agent_runner.model.exhaustion:recheck`, `agent_runner.model.exhaustion:mark_dfx_key`, `agent_runner.model.limits:apply`, `agent_runner.model.limits:full_until`, `agent_runner.model.limits:STREAK`, `agent_runner.model.limits:STREAK_S`, `agent_runner.model.limits:PROBE_S`,
  `agent_runner.model.limits:CHECK_S`, `agent_runner.model.limits:DFX_KEY_S`, `agent_runner.model.limits:WHOLE`
- kind: measure-decide, threshold, local-state
- decides: an access is exhausted until the provider's reset when a whole window reads 100 %, or for 900 s after three `429` within 300 s, or 120 s after a `402` of the DFX key; and when it is released.
- inputs: `usage` statuses of this device's sessions, usage-endpoint reads with the token, `runner.access_limit`, wall clock.
- hub knows today: for the owner's own subscription the `quota` item with `limited` (`hub.quota_limit`); it applies the same window rule itself in `src/agent_hub/models/quotas.py` `subscription_state`.
- two devices differ: the mark lives on the device that saw the `429` or measured the owner; a session starting elsewhere on the same subscription sees no mark; the hub's page and the device disagree.
- verdict: moves
- why: one central limit table fed by the relay's answers and the central polling.
- adr538: P3 (relay reads exhaustion), P2 (polling)
- risk: high

### MQ-29  The week of a required model's family
- where: `src/agent_runner/model/limits.py` `model_week_until` (277), `family` (271), `Limits.week_until` (140), `Limits.used_up` (148); `src/agent_runner/model/access.py` `_week` (352)
- names: `agent_runner.model.limits:model_week_until`, `agent_runner.model.limits:family`, `agent_runner.model.limits:FAMILIES`, `agent_runner.model.limits:Limits.week_until`, `agent_runner.model.limits:Limits.used_up`, `agent_runner.model.operator:Pool.week_full`
- kind: policy-check, estimate
- decides: a session with a required model skips or leaves a subscription whose `weekly:<family>` window is full; a window without reset counts for `fetched_at + 900 s`.
- inputs: this device's latest reading of the access, the model ID.
- hub knows today: the same rule and family list exist in `src/agent_hub/models/quotas.py` (`FAMILIES`, `week_family`, `model_family`).
- two devices differ: readings are per device (memory only), so one device pauses the session and another does not; two copies of the family list can drift.
- verdict: moves
- why: one rule in one place, applied to the central readings.
- adr538: P3
- risk: high

### MQ-30  Which model runs, and what the gateway allows
- where: `src/agent_runner/model/selection.py` `choose_model` (88), `platform_env` (94); `src/agent_runner/model/access.py` `serves` (474), `refusal` (483); `src/agent_runner/model/catalog.py` `load_catalog` (202); `src/agent_runner/model/provision.py` `platform_credential` (99), `_models` (118)
- names: `agent_runner.model.selection:choose_model`, `agent_runner.model.selection:platform_env`, `agent_runner.model.selection:CONTEXT_ASSUMED`, `agent_runner.model.selection:OUTPUT_ASSUMED`, `agent_runner.model.access:serves`, `agent_runner.model.access:refusal`, `agent_runner.model.catalog:load_catalog`, `agent_runner.model.catalog:PACKAGED`, `agent_runner.model.provision:platform_credential`
- kind: choose, fallback, local-state, policy-check
- decides: the owner's model when the device's catalog allows it for the access kind, else silently the kind's default; the allowed models, context limits and provider allow-list given to the gateway.
- inputs: the packaged `model-catalog.json` of the runner's version or `AGENT_RUNNER_MODEL_CATALOG`.
- hub knows today: it has its own catalog and checks a task's model (`src/agent_hub/models/allowed.py`); it does not know the device's catalog.
- two devices differ: an older or replaced catalog runs another model, allows other providers, or refuses a model the hub accepted.
- verdict: moves
- why: the hub should send the model and the allow-lists it decided; the device needs no catalog.
- adr538: P3 (partly; the gateway keeps its allow-list but the source is not named)
- risk: high

### MQ-31  Pricing of usage
- where: `src/agent_runner/model/usage.py` `usage_item` (158), `COST_BASIS` (89); `src/agent_runner/model/catalog.py` `Catalog.list_cost_micro_usd` (112)
- names: `agent_runner.model.usage:usage_item`, `agent_runner.model.usage:COST_BASIS`, `agent_runner.model.catalog:Catalog.list_cost_micro_usd`, `agent_runner.model.catalog:PRICED_TOKENS`
- kind: estimate
- decides: `cost_micro_usd` of every request: the provider's cost for `platform`, else tokens times the list price of the device's catalog; a model without price costs 0.
- inputs: the guest's `usage` record, the device's catalog.
- hub knows today: it receives tokens and the device's cost figure, and has price lists of its own for charging (per the docstring of `model/merge.py`).
- two devices differ: other catalog prices give other cost figures for the same tokens, which feed budgets and the shown cost.
- verdict: moves
- why: the device should report tokens and the provider's cost; the hub prices.
- adr538: P3 (relay reads usage)
- risk: high

### MQ-32  Remembering that an access does not cover a model
- where: `src/agent_runner/model/revocation.py` `_model_refused` (135); `src/agent_runner/model/limits.py` `Limits.refuse_model` (127), `Limits.refuses` (132)
- names: `agent_runner.model.revocation:_model_refused`, `agent_runner.model.limits:Limits.refuse_model`, `agent_runner.model.limits:Limits.refuses`, `agent_runner.model.limits:REFUSED_MODEL_S`
- kind: measure-decide, threshold, local-state
- decides: an access that answered "model not in plan" is left out for that model for 6 h, in memory only.
- inputs: `usage` records.
- hub knows today: nothing (only a later audit `model_unavailable`).
- two devices differ: every device and every restart learns it again by a failed request of a user's session.
- verdict: moves
- why: the relay sees the refusal once for all.
- adr538: P3
- risk: medium

### MQ-33  No access left: wait, start on a used-up access, or fail
- where: `src/agent_runner/model/access.py` `resolve` (611-621), `Walk.wait` (310), `Walk.earliest` (316), `hold` (739); `src/agent_runner/model/session_request.py` `amend` (22)
- names: `agent_runner.model.access:resolve`, `agent_runner.model.access:Walk.wait`, `agent_runner.model.access:Walk.earliest`, `agent_runner.model.access:hold`, `agent_runner.model.access:QUOTA`, `agent_runner.model.access:UNAVAILABLE`, `agent_runner.model.session_request:amend`, `agent_runner.model.pauses:pend`
- kind: choose, schedule, admit
- decides: a main session starts on the access with the earliest release and its first prompt is held back; a subagent fails `model_quota_exhausted`; without any release the start fails.
- inputs: the walk's releases, the organization's credit state.
- hub knows today: the outcome (`session_wait`, the failure reason); it runs its own retry for `model_access_unavailable` in `src/agent_hub/sessions/model_retry.py`.
- two devices differ: the wait time and the DFX choice shown to the person depend on the device's limits.
- verdict: moves
- why: the hub should hold a session it cannot serve before any VM is ordered.
- adr538: P3
- risk: high

### MQ-34  Moving, pausing and continuing running sessions
- where: `src/agent_runner/model/fallback.py` `run_once` (516), `_run` (528), `check` (233), `_used_up` (212), `carry_on` (332), `_continue` (284), `_pause_guest` (189); `src/agent_runner/model/tasks.py` `run_fallback` (63)
- names: `agent_runner.model.fallback:run_once`, `agent_runner.model.fallback:check`, `agent_runner.model.fallback:_used_up`, `agent_runner.model.fallback:carry_on`, `agent_runner.model.fallback:_continue`, `agent_runner.model.fallback:_pause_guest`, `agent_runner.model.fallback:TICK_S`, `agent_runner.model.fallback:SUSPENDABLE`, `agent_runner.model.pauses:record`
- kind: schedule, fallback, choose, local-state
- decides: every 5 s: interrupt a running turn and suspend the session, switch it to another access kind, stop a subagent, or end a pause and resume; "credit first" and "no flapping" are its own rules.
- inputs: MQ-28 limits, `runner.model_pause`, session rows.
- hub knows today: the transitions with their reasons and the audit `session.model_switched`.
- two devices differ: a turn is interrupted on one device and not on another for the same subscription state.
- verdict: moves
- why: the hub should order "pause", "resume on access X"; the device carries out interrupt and suspend on its guest.
- adr538: none (P3 covers the detection only; the pause logic is not named)
- risk: high

### MQ-35  Prompts the device writes to a session by itself
- where: `src/agent_runner/model/fallback.py` `sentence` (144), `prompt_id` (155), `_continue` (305-326), `_renewed` (463); `src/agent_runner/model/retry.py` `_continue` (139)
- names: `agent_runner.model.fallback:SWITCHED`, `agent_runner.model.fallback:AVAILABLE`, `agent_runner.model.fallback:REMOVED`, `agent_runner.model.fallback:RENEWED`, `agent_runner.model.fallback:MODEL_SERVED`, `agent_runner.model.fallback:sentence`, `agent_runner.model.fallback:prompt_id`, `agent_runner.model.retry:CONTINUATION`
- kind: policy-check, choose
- decides: the text of a platform instruction, and for which person the continued turn acts (`acting.still_acting`, outside this group).
- inputs: the pause row, the workgroup's member state on the device.
- hub knows today: the audit `session.continued`; not the text.
- two devices differ: wording by version; the acting person is judged against the device's copy of the logs.
- verdict: moves
- why: a platform instruction should come from the hub like every other instruction.
- adr538: P7 (the path of prompts, D-538-3)
- risk: medium

### MQ-36  Carrying on after a refused token
- where: `src/agent_runner/model/fallback.py` `renew` (378), `_model_refused` (400), `_give_up` (428); `src/agent_runner/model/revocation.py` `observe` (106), `renewed` (163), `settle` (171)
- names: `agent_runner.model.fallback:renew`, `agent_runner.model.fallback:_model_refused`, `agent_runner.model.revocation:observe`, `agent_runner.model.revocation:renewed`, `agent_runner.model.revocation:MAX_TRIES`, `agent_runner.model.revocation:WAIT_S`, `agent_runner.model.revocation:FRESH_S`
- kind: retry-policy, threshold, local-state
- decides: after a `401` the session's prompts are held, it is continued up to 3 times once a new credential is there, and given up after 300 s; all marks are memory only.
- inputs: `usage` records, provisioning stamps.
- hub knows today: the audit cause `renewed` or `model_unavailable`.
- two devices differ: a restart forgets the mark and the session sits idle with an error.
- verdict: removed
- why: with the relay injecting the current credential no session holds a revoked token.
- adr538: P3
- risk: medium

### MQ-37  Continuing a turn that a rate limit ended
- where: `src/agent_runner/model/retry.py` `observe` (82), `run_once` (123), `_continue` (139), `_scheduled` (243-258 at b725ce36)
- names: `agent_runner.model.retry:observe`, `agent_runner.model.retry:run_once`, `agent_runner.model.retry:RETRYABLE`, `agent_runner.model.retry:BACKOFF_S`, `agent_runner.model.retry:MAX_ATTEMPTS`, `agent_runner.model.retry:LOGIN_REFUSED`, `agent_runner.model.retry:LOGIN_CONTINUATION`, `agent_runner.model.retry:_scheduled`
- kind: retry-policy, schedule, local-state
- decides: an idle main session with `rate_limit`, `overloaded` or `server_error` is continued after 10 (60 until 2026-12-11), 180 and 600 s, never before the provider's `Retry-After` of the turn's last refusal (a later answered request of the session - status below 400, no `Retry-After` - forgets the noted wait, `retry.answered`; otherwise it is kept until the turn ends), at most three times;
  dropped when a person's prompt waits.
  A subagent is continued after `authentication_failed` as well, as often and after the waits the hub orders (`model_fallback.retry`, from a hub that sends none `model_fallback.child_login`), never without such an order; which access it continues on is the hub's order too.
  The provider's `Retry-After` holds that continuation only towards a hub that sends no `model_fallback.retry`.
  Towards a hub with `model_fallback.api` 6 the waits, the spread and the counts are the hub's for every class (`model_fallback.retry`, ADR-4686), and the runner only carries them out; its own values hold towards an older hub alone.
  That choice is the device's own (`_scheduled`): when the desired state holds no `model_fallback.retry`, it takes its own waits and counts (`backoff`, AD-01) instead of leaving the turn open, a fallback to a rule of its own that the guard's list had named a format and that moves with the schedule.
- inputs: the guest's `session.state` records, the provider's `Retry-After` of the turn's last refusal (the guest's `usage.retry_after`, forgotten at a later answered request, kept as `runner.turn_retry.not_before`), `runner.turn_retry`, the wall clock.
- hub knows today: since 2026-12-11 the time of each scheduled continuation (`session_wait` with the cause `model_retry`, `hub.session.retry_wait_until`), only to show it in the task (`blocked/model_retry`); since ADR-4686 it decides the schedule.
  A subagent's refused sign-in (`authentication_failed`) is continued by the same schedule with a count of its own, earlier once its gateway got another credential, and sends no time to a hub with the schedule.
  With the `access_observation` of a `429` it also receives the provider's `Retry-After` (`retry_after`) and marks the access used up when that wait is longer than its streak window (a decision of the hub, not of the device).
- two devices differ: only by version; the row is lost when the session moves to another device.
- verdict: moves
- why: the hub already owns retries of sessions (`src/agent_hub/sessions/retry.py`, `model_retry.py`) and should own this one.
- adr538: none
- risk: medium

### MQ-38  Renewing, moving and withdrawing a running session's credential
- where: `src/agent_runner/model/gateways.py` `refresh_all` (663), `refresh` (621), `target` (169), `owner_target` (419), `withdraw` (527), `on_purge` (688); `src/agent_runner/model/tasks.py` `tick` (37)
- names: `agent_runner.model.gateways:refresh_all`, `agent_runner.model.gateways:target`, `agent_runner.model.gateways:withdraw`, `agent_runner.model.gateways:KEEP`, `agent_runner.model.gateways:ENDED`, `agent_runner.model.gateways:RENEWED`, `agent_runner.model.gateways:MOVABLE`, `agent_runner.model.tasks:TICK_S`
- kind: choose, fallback, schedule, admit
- decides: every 2 s and on every desired state: keep, re-provision, move the session to another pool entry, or take the access away and fail the session with `model_access_unavailable`.
- inputs: the credential cache, the pool, the stamps in memory.
- hub knows today: the failure or pause as outcome.
- two devices differ: a device that missed a record version or cannot open it keeps an old token; a device fails a session another would have moved.
- verdict: removed
- why: the gateway holds a session grant, not a credential; withdrawal becomes the central executor ending the grant.
- adr538: P3
- risk: high

### MQ-39  Re-provisioning after a guest restart
- where: `src/agent_runner/model/gateways.py` `credential_missing` (764), `reprovision` (785)
- names: `agent_runner.model.gateways:credential_missing`, `agent_runner.model.gateways:reprovision`, `agent_runner.model.gateways:COOLDOWN_S`
- kind: retry-policy, threshold
- decides: a gateway that lost its credential gets it again at once, at most every 10 s.
- inputs: the guest's journal record.
- hub knows today: nothing.
- two devices differ: no cross-device effect.
- verdict: removed
- why: replaced by handing the sealed grant again, which the device carries without deciding.
- adr538: P3
- risk: low

### MQ-40  The platform budget: refusal and the device's estimate of uncounted cost
- where: `src/agent_runner/model/provision.py` `platform_budget` (78), `budget_exhausted` (168); `src/agent_runner/model/access.py` `_platform_step` (434), `platform_body` (261); `src/agent_runner/model/uncounted.py` `budget` (124), `uncounted_micro` (95), `Marks.keep` (55); `src/agent_runner/model/gateways.py` `platform_budget_spent` (732)
- names: `agent_runner.model.provision:platform_budget`, `agent_runner.model.provision:budget_exhausted`, `agent_runner.model.access:BUDGET`, `agent_runner.model.uncounted:budget`, `agent_runner.model.uncounted:uncounted_micro`, `agent_runner.model.uncounted:Marks.keep`, `agent_runner.model.uncounted:MAX_ITEMS`, `agent_runner.model.gateways:platform_budget_spent`
- kind: admit, estimate, local-state
- decides: refuses a platform session or subagent when the day's budget is spent; adds its own not yet counted cost to the hub's amount and never lets the amount fall within a day; a malformed budget counts as spent.
- inputs: `platform_budget` of the desired state, the device's outbox and pending usage.
- hub knows today: the authoritative limit and spent amount; not the device's additions.
- two devices differ: each device adds only its own uncounted cost, so several devices of one organization overshoot together; the refusal moment differs per device.
- verdict: moves
- why: the relay meters every request centrally and can refuse there.
- adr538: P3
- risk: high

### MQ-41  Accepting a DFX key envelope on an organization's device
- where: `src/agent_runner/model/dfxkey.py` `verify_envelope` (172), `open_envelope` (199), `accept` (283), `org_key` (317), `platform_key` (337)
- names: `agent_runner.model.dfxkey:verify_envelope`, `agent_runner.model.dfxkey:open_envelope`, `agent_runner.model.dfxkey:accept`, `agent_runner.model.dfxkey:org_key`, `agent_runner.model.dfxkey:platform_key`, `agent_runner.model.dfxkey:REASONS`
- kind: admit, policy-check
- decides: an envelope is taken only when it names this device and its KEM key, an organization it serves, and is signed by a platform device certified now.
- inputs: the hub's `dfx_key_held`, the verified logs, the device's keys.
- hub knows today: it lists the envelopes (`src/agent_hub/models/dfx.py`); it cannot open them.
- two devices differ: none intended; each device checks its own envelope.
- verdict: stays
- why: a cryptographic check that protects the device from the hub (zero trust); it concerns devices of an organization, which keep their provisioning until D-538-1.
- adr538: none (D-538-1; the platform-device branch `read_platform_key` goes with P3/P6)
- risk: low

### MQ-42  The pool organization of a hosted orchestrator
- where: `src/agent_runner/model/hosted.py` `pool_org_of` (70), `org_for` (102); `src/agent_runner/model/access.py` `_hosted_step` (513)
- names: `agent_runner.model.hosted:pool_org_of`, `agent_runner.model.hosted:pool_org`, `agent_runner.model.hosted:org_for`, `agent_runner.model.access:_hosted_step`
- kind: choose, rank
- decides: the orchestrator's session uses the pool of the first organization by ID in which this device acts, the owner is a member and the pool serves.
- inputs: the device's verified logs and its own set of organizations, the profile the hub lists.
- hub knows today: the profile; not which organization's pool was taken.
- two devices differ: devices acting in different organizations pick different pools, or none (the session then waits on the owner's own subscription).
- verdict: moves
- why: membership and grants are hub data; the choice should not depend on which organizations a device serves.
- adr538: P3
- risk: high

### MQ-43  What the device remembers of a session's access and model
- where: `src/agent_runner/model/access.py` `Provisions` (129), `_remember` (644), `stored_access` (654), `_audit` (687)
- names: `agent_runner.model.access:Provisions`, `agent_runner.model.access:Provisions.withdrawn`, `agent_runner.model.access:_remember`, `agent_runner.model.access:stored_access`, `agent_runner.model.access:_audit`
- kind: local-state
- decides: from memory and `runner.session.model_label`/`model_key`: whether a switch is reported and with which cause, and whether a running session changes its model at its next turn (unknown after a daemon restart, so it keeps its model until the next resume).
- inputs: per-daemon memory, local rows.
- hub knows today: `model_access` and the audit when one is written.
- two devices differ: after a restart or a move the history is gone: no switch audit, a cleared task model is not applied.
- verdict: moves
- why: the hub should keep which access and model a session runs on.
- adr538: P3
- risk: medium

### MQ-44  Standing in for a session the hub has not listed yet
- where: `src/agent_runner/model/access.py` `_steps` (553-559); `src/agent_runner/model/policy.py` `kin` (72)
- names: `agent_runner.model.policy:kin`
- kind: fallback
- decides: a subagent started before the next desired state takes preference, settings and required model from its parent's or another session's entry of the same task and owner.
- inputs: the last desired state.
- hub knows today: it registers the subagent, but the device does not wait for its entry.
- two devices differ: with no sibling entry on the device the defaults of MQ-22 apply.
- verdict: removed
- why: when the hub answers `subagent.request` with the session's parameters, nothing has to be guessed (listed apart from MQ-22 because it is the ordering problem, not the rule).
- adr538: none
- risk: medium

### MQ-45  Merging usage reports over 10 seconds
- where: `src/agent_runner/model/merge.py` `add` (86), `flush` (109), `mergeable` (69)
- names: `agent_runner.model.merge:add`, `agent_runner.model.merge:flush`, `agent_runner.model.merge:mergeable`, `agent_runner.model.merge:WINDOW_S`, `agent_runner.model.merge:TICK_S`
- kind: schedule, threshold
- decides: one usage item per session and 10 s, split at a change of model, origin, person, subscription or UTC day; `at` is the newest request's time.
- inputs: journal records, the device's wall clock.
- hub knows today: the merged items.
- two devices differ: the docstring states that a price-list change inside a window prices up to 10 s with the newer list.
- verdict: stays
- why: a reporting buffer that keeps the outbox small; unsure, because the split rule mirrors the hub's billing keys and must follow them.
- adr538: none
- risk: low

### MQ-46  Which subscription and origin a request is booked to
- where: `src/agent_runner/model/served.py` `record_of`, `marked`, `note`, `attributed`, `of_request`; `src/agent_runner/model/usage.py` `handle`
- names: `agent_runner.model.served:record_of`, `agent_runner.model.served:marked`, `agent_runner.model.served:note`, `agent_runner.model.served:attributed`, `agent_runner.model.served:of_request`, `agent_runner.model.usage:handle`
- kind: estimate, fallback
- decides: the `subscription_id` (and through `billing.origin`, outside this group, the `access_origin`) of a usage item: the record each delivered credential was opened from, as the guest's usage record names it; for a record that names none the only one the session ever held.
- inputs: the stamp of the delivery, the guest's usage record, `runner.session.held_records`, the session's access order; for the origin `runner.session` and `runner.operator_binding`.
- hub knows today: what the device reports; it charges by it.
- two devices differ: a guest without the change `USAGE-SERVED-BY` names no record, so its usage after a move is booked to none and its access kind is `unknown`.
- verdict: moves
- why: the party that chose the access (MQ-21, MQ-25) knows it and should stamp the usage.
- adr538: P3
- risk: medium

### MQ-47  When subscriptions and the platform key are measured
- where: `src/agent_runner/quota/tasks.py` `run` (57), `tick` (36); `src/agent_runner/quota/subscription.py` `SubscriptionPoller.tick` (160), `SubscriptionPoller.eligible` (110);
  `src/agent_runner/quota/further.py` `FurtherPoller.due` (306), `FurtherPoller.again` (335); `src/agent_runner/quota/renewal.py` `EARLY_RETRY_S`; `src/agent_runner/quota/reader.py` `backoff` (57); `src/agent_runner/quota/openrouter.py` `SpendPoller.tick` (53)
- names: `agent_runner.quota.tasks:TICK_S`, `agent_runner.quota.reader:POLL_S`, `agent_runner.quota.reader:RATE_LIMIT_MIN_S`, `agent_runner.quota.reader:MAX_RETRY_AFTER_S`, `agent_runner.quota.renewal:EARLY_RETRY_S`, `agent_runner.quota.openrouter:STALE_S`, `agent_runner.quota.subscription:SubscriptionPoller.eligible`
- kind: schedule, threshold, retry-policy, local-state
- decides: every 900 s per owner, record or key, also after `401`/`403`; at least 300 s after `429`; a provider that names no address is asked once per record version; early retries of a new version; all schedules in memory.
- inputs: the hub's `quota_poll_owners` (the hub elects the device, `src/agent_hub/usage/polling.py`), the device's clock.
- hub knows today: who measures (it decides that) and the readings; not the schedule.
- two devices differ: when the election moves, the new device starts all schedules at zero and reads at once, also inside a provider's `429` wait; every platform device with the key file polls the platform key.
- verdict: moves
- why: measurement needs the token, so it goes to the central executor with its schedule.
- adr538: P2
- risk: medium

### MQ-48  Every device with a pool measures every pool entry and marks it for itself
- where: gone since 2026-12-27 with `quota/operator.py`: a token file is no subscription (ADR-538 section 5a), and the entries of the pool are measured like every further subscription (MQ-47); the lines below describe the time before.
- names: `agent_runner.quota.operator:OperatorPoller.tick`, `agent_runner.quota.operator:POLL_S` (both gone), `agent_runner.model.exhaustion:note_quota`
- kind: schedule, measure-decide, local-state
- decides: reads the usage endpoint of each token file and shared entry every 900 s and uses the reading locally for exhaustion (MQ-28) and the choice (MQ-25).
- inputs: the pool's tokens.
- hub knows today: the snapshot of token files (`operator_quota`); there is no election for these reads.
- two devices differ: N devices read the same subscription N times with different timing and hold different figures.
- verdict: moves
- why: one central reading per subscription.
- adr538: P2
- risk: high

### MQ-49  Judging what an unmeasurable subscription needs
- where: `src/agent_runner/quota/need.py` `cause` (102), `judge` (117), `judge_primary` (126); `src/agent_runner/quota/further.py` `FurtherPoller.need_of` (264); `src/agent_runner/quota/subscription.py` `SubscriptionPoller.with_need` (284); `src/agent_runner/quota/program_renewal.py` `ProgramRenewer._report`, `ProgramRenewer.usage_settled` (the second program's login)
- names: `agent_runner.quota.need:cause`, `agent_runner.quota.need:judge`, `agent_runner.quota.need:judge_primary`, `agent_runner.quota.need:with_end`, `agent_runner.quota.need:EXPIRING_S`, `agent_runner.quota.need:Watch`
- kind: policy-check, estimate
- decides: the cause and blocker shown to the person (expiring within 6 h, expired, refused, renewal failed; mailbox missing, human check, login failed, manual);
  `login_ending` by the lead the hub names (`subscriptions.login_ends_lead_s`) once the usage endpoint took the token, since only the opened record holds the time.
- inputs: the opened record, the endpoint's answer, the outcome of the device's own login.
- hub knows today: the result in `quota.need`.
- two devices differ: the blocker of a failed login is kept by one device (`runner.login_refusal`); after an election move it is gone and the login is tried again.
- verdict: moves
- why: needs the opened record, so the central executor judges.
- adr538: P2
- risk: medium

### MQ-50  Starting a login at the provider by itself
- where: `src/agent_runner/quota/own_logins.py` `OwnLogins` (`can_sign_in`, `start`, `ended`, `blocker`, both programs); `src/agent_runner/quota/further.py` `FurtherPoller.attend`, `FurtherPoller.harvest`; `src/agent_runner/quota/subscription.py` `SubscriptionPoller.attend`; `src/agent_runner/quota/program_renewal.py` `ProgramRenewer._report`
- names: `agent_runner.quota.further:FurtherPoller.attend`, `agent_runner.quota.further:FurtherPoller.harvest`, `agent_runner.quota.program_renewal:ProgramRenewer._report`, `agent_runner.quota.own_logins:OwnLogins.can_sign_in`, `agent_runner.quota.own_logins:OwnLogins.start`, `agent_runner.quota.own_logins:RETRY_S`
- kind: schedule, retry-policy, choose
- decides: logs a subscription in again without a person when it has a need and a mailbox, one login per record, again after 1 h or 6 h by blocker.
- inputs: MQ-49, the mailbox record, memory, the failure kept in `runner.login_refusal`.
- hub knows today: nothing until the need is reported.
- two devices differ: "never two devices at once" rests only on the hub's election; a move during a login starts a second one, and repeated logins can trigger the provider's human check.
- verdict: moves
- why: the login itself moves to the central executor, with the decision to start it.
- adr538: P2
- risk: high

### MQ-51  Renewing refresh tokens and resolving write conflicts
- where: `src/agent_runner/quota/renewal.py` `Renewer.renew` (220), `Renewer._exchange` (258), `flush` (155), `_rebase` (188), `Renewer._refused` (308), `Renewer.waits`, `_fields` (346);
  `src/agent_runner/quota/further.py` `FurtherPoller.renew_due` (147), `FurtherPoller.renewal_waits`; `src/agent_runner/quota/refusals.py` `Known.settles`, `settled`; `src/agent_runner/quota/subscription.py` `SubscriptionPoller.renew_due`, `SubscriptionPoller.refused`; `src/agent_runner/model/gateways.py` `hand_over` (714)
- names: `agent_runner.quota.renewal:Renewer.renew`, `agent_runner.quota.renewal:RENEW_BEFORE_S`, `agent_runner.quota.renewal:RETRY_S`, `agent_runner.quota.renewal:DEFAULT_EXPIRES_IN`, `agent_runner.quota.renewal:flush`, `agent_runner.quota.renewal:_rebase`, `agent_runner.quota.renewal:Renewer._refused`, `agent_runner.model.gateways:hand_over`
- kind: schedule, retry-policy, choose, local-state
- decides: renews 1800 s before expiry or at once after a `401`; keeps the new refresh token in `runner.subscription_renewal` until the hub confirmed it; renews one version once after a `401` and keeps that version in `runner.login_refusal`; on a conflict decides whose tokens win; marks a record "log in again"; gives its own sessions the new token before the hub has it;
  waits 60 s for the answer; logs one word for the reason of a refusal, which decides nothing (`refusal_words`).
- inputs: the opened record, the provider's answer, the device's clock and store.
- hub knows today: the new record version once written.
- two devices differ: the only copy of a rotated refresh token sits on one device until the write succeeds: a lost device loses the login; sessions on other devices run with a revoked token until their pool refreshes.
- verdict: moves
- why: ADR-538 moves renewal and the pending rows to the central executor.
- adr538: P2 (renewal, pending rows), P3 (`hand_over` removed)
- risk: high

### MQ-52  Re-sealing records under a newer key epoch
- where: `src/agent_runner/quota/further.py` `FurtherPoller.tick` (178-181)
- names: `agent_runner.quota.further:FurtherPoller.tick`, `agent_runner.quota.further:FurtherPoller.reseal_after`
- kind: schedule
- decides: before a measurement, re-seals a further subscription under the newest `CK` epoch the device holds, one try per 900 s.
- inputs: the device's key epochs.
- hub knows today: the new version.
- two devices differ: a device with an older epoch does not re-seal; little effect.
- verdict: moves
- why: a function of `CK`, which leaves the runner devices.
- adr538: P2 (with P5/P6 for the key)
- risk: low

## Notes

- **"Central" has two targets.**
  ADR-538 moves most of the model and quota logic to the central executor and its model relay, not into the hub process, because the hub must stay blind.
  For the owner's rule both are central.
  Decisions that need only metadata (placement, settings, budgets, retries, CI job placement) can go to the hub; decisions that need a token or plaintext go to the central executor.
  The later work package must say which for each item.
- **Pull request #818 (the hub chooses the subscription of a session):** MQ-21, MQ-22, MQ-23, MQ-24, MQ-25, MQ-33, MQ-42, MQ-44 directly; MQ-26, MQ-28, MQ-29, MQ-32 are its inputs (a central chooser needs central limits); MQ-46 follows from it.
- **Pull request #819 (one load score per device):** MQ-08 and MQ-16.
  CI VMs are admitted by the device's own admission behind the hub's back, so a load score that ignores the CI queue places sessions on a device about to be filled by CI.
- **Rules that already exist twice** (runner and hub), so they can drift today:
  - the access walk and the crossing rule: `agent_runner.model.access._steps` and `src/agent_hub/models/choice.py` (`PREFERRED`, `_crossing`);
  - the "used up" rule and the model families: `agent_runner.model.limits` (`full_until`, `FAMILIES`) and `src/agent_hub/models/quotas.py` (`subscription_state`, `FAMILIES`);
  - the model catalog (MQ-30) and the price lists (MQ-31).
    Moving the runner side removes the duplicate; the hub's display code then becomes the single rule.
- **Implement together:**
  - MQ-21 to MQ-29 with MQ-38: one change, "the choice and the limits are central; the device gets an access as a parameter".
  - MQ-34 to MQ-37: one change, "pause, continue and retry are ordered by the hub".
    They depend on the first group.
  - MQ-47 to MQ-52: the content of ADR-538 P2.
  - MQ-01 to MQ-14: the content of ADR-538 P4, plus three things P4 does not name: MQ-02 (repository list and release rules as central settings), MQ-08/MQ-16 (placement), MQ-15 (merge-gate setting).
- **Not covered by any ADR-538 package:** MQ-02, MQ-08, MQ-09, MQ-15, MQ-16, MQ-18, MQ-37, MQ-44, and the pause logic of MQ-34.
- **Local tables that hold decision state** and need a central home or a hand-over on a move: `runner.access_limit`, `runner.operator_binding`, `runner.operator_origin`, `runner.model_pause`, `runner.turn_retry`, `runner.subscription_renewal`, `runner.login_refusal`, `runner.usage_pending`, `runner.dfx_key`, `runner.session.model_label`/`model_key`.
  Memory-only state lost at every restart: the pool's readings and deferrals, the model refusals, the revocation marks, `Provisions`, all quota schedules, the whole CI controller and CI area.
- **Device settings met in this group** that change behaviour per device:
  - runner settings: `AGENT_RUNNER_MODEL_CATALOG`, `_MODEL_UPSTREAM_ANTHROPIC`, `_MODEL_UPSTREAM_OPENROUTER`, `_OPENROUTER_KEY_FILE`, `_ANTHROPIC_USAGE_URL`, `_CLAUDE_TOKEN_URL`, `_CLAUDE_OAUTH_CLIENT_ID` (until 2026-12-27 also `_OPERATOR_SUBSCRIPTION_DIR` and `_OPERATOR_SUBSCRIPTION_ORGS`, which are ignored now);
  - the files `<home>/ci/area.json` and the controller's configuration.
    ADR-538 section 6 refuses most of the runner settings after the strip, but not `AGENT_RUNNER_MODEL_CATALOG` and neither CI file.
- **Stays without an item:**
  - `ci/link.py`: the local socket (`CALL_TIMEOUT`, `LINE_MAX`) is transport;
  - `ci/area.py`: the formal checks of the local controller's requests and the unpack script;
  - `ci/controller.py` `sweep_spool` with `ARCHIVE_KEEP_S`, and `ci/github.py` `ARCHIVE_MAX`: housekeeping of the device's own disk;
  - `model/policy.py` `api`/`renewed_api`, `model/served.py` `api`, `quota/account.py` `api`, `quota/need.py` `api`, `quota/further.py` `api`: wire compatibility with an older hub;
  - `quota/parsers.py`: the window mapping is parsing.
- **Credential functions without a decision item** (they move with ADR-538 as credentials, not as decisions): the App JWT and the installation-token cache of `ci/github.py` (P4), the profile read of `quota/account.py` (P2), `model/provision.py` `read_platform_key` (P3/P6).
- **Not verified:** `src/agent_hub` was not searched exhaustively for a CI hold, a merge-gate setting or a migration notice.
  Where an item says the hub knows "nothing", it means nothing in the hub files that were opened: `models/choice.py`, `models/quotas.py`, `usage/polling.py`, `sessions/model_retry.py`, and the matches for the device-state sections.
- **Outside this group but called by its decisions:** `agent_runner.admission`/`workvm.manager.WorkVms.can_start` and `obtain` (CI admission), `agent_runner.github.migration_numbers.settle`, `agent_runner.github.merge` (the gate itself), `agent_runner.billing.state.origin`, `agent_runner.billing.pause`, `agent_runner.credentials.acting`, `agent_runner.login.unattended`,
  `agent_runner.workvm.full_suite.reviewed`, `agent_runner.prompts.deliver.Deliverer._new_model`.
