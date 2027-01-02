# Coordination on the device: inventory and moves

Status: working basis, 2026-12-15, read at `develop` 6bb135b.
Owner's rule [E-88](KONZEPT.md#e-88) (2026-12-15): hub work runs only on the hub; a runner device runs CI jobs, the sessions of tasks and Ubuntu VMs, plus only what these strictly need ([ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md)).
This inventory lists, each with its class, what the runner's registries hold (daemon tasks, device request kinds, reconcile steps and WebSocket hints, `agent_runner.registry`), every route of the hub's device API the device's code names and every module of the device that calls GitHub.
The device's code is `src/agent_runner`, `src/agent_guest` and the legacy modules the runner imports (the list of `test_runner_decisions.py`, ADR-820 section 1).
It is the counterpart of [runner-logic-inventory.md](runner-logic-inventory.md) (rule [E-76](KONZEPT.md#e-76), decisions) for coordination.
Since rule [E-96](KONZEPT.md#e-96) (2026-12-22) the execution that stays on a device runs inside its VMs, and on macOS only the launcher of [ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md); [runner-host-inventory.md](runner-host-inventory.md) maps each class of this inventory to its place.
The guard `tests/platform/test_runner_coordination.py` keeps it true: the files of `tests/platform/runner_coordination/` name every entry, `execution.json` with its class and one file per work package that still has entries (`P2.json` to `P12.json`, `P11a.json`; P1 is done) for the coordination it moves.
Each package file has its own `ceiling`, which only goes down (`tests/platform/test_runner_coordination_ceiling.py`), so parallel work packages never edit the same file.
What the guard does not cover (a function inside a module, a path the scan does not know) is listed under "Limits of the guard".

## Classes

- `execution:CI`: running a CI check in a VM the hub ordered.
- `execution:session`: running the session of a task: its agent program, operations, prompts, subagents, checkpoints and model use.
- `execution:VM`: running Ubuntu VMs: work VMs, guests, the pool, the Mac.
- `execution:support`: what the three strictly need: pairing, heartbeat, capacity, transport, the local store and its sync, retention of the device's own files, metrics, the self-check, receiving the device's own jobs and reporting their results.
- `credential`: a credential function of [ADR-538](adr/538-a-runner-is-only-hardware.md) (logins, quota and subscription measuring, the model relay, DFX keys); it moves to the central executor with ADR-538, not with ADR-1316.
- coordination: everything else; the entry names the work package (P1 to P12) that moves it to the hub.
  A task, step or module that does coordination besides execution carries the package until the coordination left it.

## Daemon tasks

The daemon tasks of the runner's registry (`<area>/tasks.py:TASKS`); `src/agent_guest` has no registry of its own.

| Task | Module | Class |
|---|---|---|
| `github_pr_watch` | `github/tasks.py` (watch; the keeper's task `github_branch_keeper` left with P9a, the moved-target check with P9b) | P9 |
| `github_approval_gate` | `github/approval_gate.py` | P10 |
| `github_events` | `github/events.py` | P12 |
| `release_update` | `install/release_order.py` | execution:support |
| `github_operator_users` | `github/operator_audit.py` | P12 |
| `telegram` | `telegram/tasks.py` | P12 |
| `github_budgets` | `github/budgets.py` (the App webhook audit `read_apps`; the budget report is support) | P12 |
| `contexts` | `contexts/tasks.py` (outcomes and obligations; checkpoints and links are support) | P8 |
| `ci` | `ci/tasks.py` (the controller's coordination; running a check is `execution:CI`) | P11a |
| `github_fix_orders` | `github/autofix.py` (hands the hub's fix orders) | execution:support |
| `notices` | `notices/tasks.py` (hands the hub's notices with the hub's text) | execution:support |
| `operations` | `operations/tasks.py` | execution:session |
| `prompts` | `prompts/tasks.py` | execution:session |
| `guestlink` | `sessions/tasks.py` | execution:session |
| `subagents` | `subagents/tasks.py` | execution:session |
| `agent_liveness` | `startguard/tasks.py` | execution:session |
| `model_fallback` | `model/tasks.py` | execution:session |
| `usage_merge` | `model/tasks.py` | execution:session |
| `vm-pool` | `vm/tasks.py` | execution:VM |
| `vm-idle` | `vm/tasks.py` | execution:VM |
| `vm-class` | `vm/tasks.py` | execution:VM |
| `workvm` | `workvm/tasks.py` | execution:VM |
| `workvm_guard` | `workvm/tasks.py` | execution:VM |
| `workvm_health` | `workvm/tasks.py` | execution:VM |
| `workvm_disk` | `workvm/tasks.py` | execution:VM |
| `workvm_placed` | `workvm/tasks.py` | execution:VM |
| `workvm_untaken` | `workvm/tasks.py` | execution:VM |
| `workvm_proof` | `workvm/tasks.py` | execution:VM |
| `mac` | `mac/tasks.py` | execution:VM |
| `inbox` | `inbox/tasks.py` | execution:support |
| `sync` | `sync/tasks.py` | execution:support |
| `ws` | `sync/tasks.py` | execution:support |
| `reconcile` | `reconcile/tasks.py` | execution:support |
| `requests` | `requests/tasks.py` | execution:support |
| `retention` | `retention/tasks.py` | execution:support |
| `self-check` | `selfcheck/tasks.py` | execution:support |
| `metrics` | `metrics/tasks.py` | execution:support |
| `loop-watch` | `metrics/tasks.py` | execution:support |
| `files-watch` | `metrics/tasks.py` | execution:support |
| `threads-watch` | `metrics/tasks.py` | execution:support |
| `billing_meter` | `billing/tasks.py` | execution:support |
| `revocation` | `assignments/tasks.py` | execution:support |
| `store-watch` | `store/tasks.py` | execution:support |
| `operator_subscriptions` | `model/tasks.py` | credential |
| `quota` | `quota/tasks.py` | credential |
| `model_relay` | `relay/tasks.py` | credential |
| `dfx_keys` | `dfxkeys/tasks.py` | credential |

## Device request kinds

The kinds of the runner's registry (`<area>/requests.py:HANDLERS`).

| Kind | Module | Class |
|---|---|---|
| `telegram.link` | `telegram/requests.py` | P12 |
| `telegram.message` | `telegram/requests.py` | credential |
| `github.connect` | `github/requests.py` | credential |
| `github.release_review` | `github/requests.py` | credential |
| `github.person_act` | `github/requests.py` | credential |
| `claude.login` | `login/requests.py` | credential |
| `program.login` | `login/requests.py` | credential |
| `credential.check` | `login/requests.py` | credential |
| `mailbox.check` | `login/requests.py` | credential |
| `mac.restore` | `mac/requests.py` | execution:VM |
| `process.profile` | `profiling/requests.py` | execution:support |
| `terminal.attach` | `terminal/requests.py` | execution:session |
| `vnc.open` | `vnc/requests.py` | execution:session |
| `browser.operate` | `workvm/requests.py` | execution:session |

## Reconcile steps

The steps of the runner's registry (`<area>/reconcile.py:STEPS`), run on every reconcile of the device's desired state.

| Step | Module | Class |
|---|---|---|
| `mode_drivers` | `modes/reconcile.py` (the drivers of working modes, WP-12) | P12 |
| `telegram` | `telegram/reconcile.py` | P12 |
| `central_builds` | `central/reconcile.py` (the central executor's steps of the image builds the hub orders, ADR-538 section 4c) | credential |
| `central_channel` | `central/reconcile.py` (a central executor reports its archive channel's address, ADR-538 step P4) | credential |
| `central_device_builds` | `central/reconcile.py` (a runner device's builds the hub placed on it, ADR-538 section 4c) | execution:CI |
| `central_images` | `central/reconcile.py` (the central executor takes, reports and serves the images of the VMs, ML-05 part 2 step 2) | credential |
| `ci_placed_checks` | `ci/reconcile.py` (a runner device's CI checks the hub placed on it from another device's controller, ML-20) | execution:CI |
| `ci_hub_checks` | `ci/reconcile.py` (the checks of the hub's own CI queue placed on a runner device, ADR-1316 P11b) | execution:CI |
| `ci_measuring` | `ci/reconcile.py` (the VMs of the measuring runs the hub placed on a runner device, ADR-2852) | execution:CI |
| `central_minted` | `central/reconcile.py` (the minted GitHub tokens handed to the central executor, ADR-538 step P4) | credential |
| `central_operations` | `central/reconcile.py` (a central executor's operation protocol and execution, ADR-538 step P4 part 6) | credential |
| `credentials` | `credentials/reconcile.py` | credential |
| `dfx_keys` | `dfxkeys/reconcile.py` | credential |
| `github_revoke` | `github/reconcile.py` | credential |
| `github_selection` | `github/reconcile.py` | credential |
| `agent_profiles` | `profiles/reconcile.py` | execution:session |
| `agent_start_timeout` | `startguard/reconcile.py` | execution:session |
| `model` | `model/reconcile.py` | execution:session |
| `model_fallback` | `model/reconcile.py` | execution:session |
| `monitor` | `monitor/reconcile.py` (its wakes' prompt is still written on the device) | P4 |
| `orchestrator` | `orchestrator/reconcile.py` | execution:session |
| `pings` | `pings/reconcile.py` (hands the hub's pings to the sessions it runs) | execution:session |
| `prompts` | `prompts/reconcile.py` | execution:session |
| `release` | `prompts/reconcile.py` | execution:session |
| `sessions` | `sessions/reconcile.py` | execution:session |
| `subagents` | `subagents/reconcile.py` | execution:session |
| `task_modes` | `modes/reconcile.py` | execution:session |
| `mac` | `mac/reconcile.py` | execution:VM |
| `vm_switch` | `vm/reconcile.py` | execution:VM |
| `workvm` | `workvm/reconcile.py` | execution:VM |
| `run_placements` | `runplace/reconcile.py` (the hub's placed test runs, E-92, ADR-1776; only while its switch `placed_test_runs` is on) | execution:VM |
| `work_placements` | `workvm/reconcile.py` (the hub's placed work VMs, E-92, ML-18; only while the device announces `work.placed`) | execution:VM |
| `revoked` | `assignments/reconcile.py` | execution:support |
| `assignments` | `assignments/reconcile.py` | execution:support |
| `billing` | `billing/reconcile.py` | execution:support |
| `catchup` | `catchup/reconcile.py` | execution:support |
| `state` | `reconcile/reconcile.py` | execution:support |
| `logs` | `reconcile/reconcile.py` | execution:support |
| `wraps` | `reconcile/reconcile.py` | execution:support |
| `decisions` | `decisions/reconcile.py` (takes the hub's decisions of the device state, ADR-820 WP-00; decides nothing) | execution:support |
| `outbox` | `sync/reconcile.py` | execution:support |
| `platform_key` | `platformkey/reconcile.py` | execution:support |
| `platformjoin` | `platformjoin/reconcile.py` | execution:support |
| `requests` | `requests/reconcile.py` | execution:support |
| `task_wipe` | `taskwipe/reconcile.py` | execution:support |

## WebSocket hints

The hint kinds of the runner's registry (`<area>/hints.py:HANDLERS`).

| Hint | Module | Class |
|---|---|---|
| `github_events` | `github/hints.py` (wakes the event feed) | P12 |
| `fix_order_now` | `github/hints.py` | execution:support |
| `notice_now` | `notices/hints.py` | execution:support |
| `credentials` | `credentials/hints.py` | credential |
| `browser` | `workvm/hints.py` | execution:session |
| `work.call` | `workvm/hints.py` (joins the calls stream of a work VM the hub placed here, ML-18) | execution:VM |
| `ping` | `pings/hints.py` | execution:session |
| `prompt` | `prompts/hints.py` | execution:session |
| `session.control` | `prompts/hints.py` | execution:session |
| `session.orchestrator` | `orchestrator/hints.py` | execution:session |
| `session.start` | `reconcile/hints.py` | execution:session |
| `decertified` | `reconcile/hints.py` | execution:support |
| `log` | `reconcile/hints.py` | execution:support |
| `reconcile` | `reconcile/hints.py` | execution:support |
| `wraps` | `reconcile/hints.py` | execution:support |
| `events` | `inbox/hints.py` | execution:support |
| `hello` | `sync/hints.py` | execution:support |
| `request` | `requests/hints.py` | execution:support |

## Coordination items

Paths are below `src/agent_runner`, except where a path names its package.

- **Pull request watch** (P3, P4, P5, P6, P7): `github/watch.py` with the route `GET`/`POST /v1/device/pr-watch` reads every linked pull request of a session on this device, its conflict and the pull request text rule (`github/pull_text.py`, P7).
  - The auto-merge facts are the hub's since ADR-1316 P5 (`agent_hub.automerge.hubfacts`): the device reads none any more and only reports the outcome of an attempt (`watch._auto_merge`, `automerge.item`).
  - The ready marking and the gate dispatch of auto-merge run there as well; the merge does not since WP-29a (RG-04): the hub's merge executor merges, and the device only reports and settles the outcome of an attempt a hub before WP-29a ordered (`POST /v1/device/auto-merge-attempts`, P6).
  - The device writes notices to the session itself (P4): the watch's `_told` (`github/watch.py` line 1637) hands the text of `automerge.tell_text` (`github/automerge.py` line 2139), with the device's own notices `NO_WORKFLOW`, `NOT_DISPATCHED` and `NOT_READY` (lines 275 to 279).
  - The device's merge under the merge lock (`automerge.carry_out` with `still` and `duties_hold`) is removed by WP-29a; an attempt an older hub still orders is recorded `outdated` with no GitHub write.
  - Its remaining GitHub calls (the Ready marking, the dispatch and the read that settles an attempt a device held before WP-29a) stay on the device until P6 moves them: `P5.json` keeps its one entry `agent_runner.github.automerge`.
  - Moves to: the hub's reader of ADR-1137 for the state (P3), the hub for text rule and merge (P7, P6), the hub's notices (P4).
  - P3, state of 2026-12-21 (pull request #1968): a link of the core organization names its pull request in the report (`pull`, only for a coordinated core repository the assignment lists in `core_repos`), the hub keeps it with the link's watch (`hub.pr_link_watch.repo_id`, `number`)
    and, only while its own records tie that pull request to the link's watching task (`hub.core_pull_task`), the assignment carries the hub's state of the link (`pull`):
    the hub derives `merged`, `closed`, `checking`, `conflict` or `clean` from its reader's row and decides when the title and text are judged again (`text_due`, against the mark `pr_link_watch.text_mark`); the device reports that state as it is (`watch._hub_round`) and decides none of it.
  - For such a link the round makes no state read at GitHub: no `GET /pulls/{n}` for the state, no base tip read for the conflict key or its merge and no batch query for the state.
  - A link of a listed repository without the hub's state (the round before its first report named it, a reader that is not `ok`, a named pull request the hub's records do not tie to its task) is reported `checking` and read nowhere (ADR-1316 section 5, no device fallback).
    Past the bound the hub names its own reason, `reader` or `untied`; it hands no link to the device as `unbound` any more (follow-up of #1968).
  - A `conflict` of a covered link is told with no read at all since P9a (pull request #1965): on exactly the head and base tip the hub names, with a notice that names the pull request, its branch and the base tip and no files, no fork and no migration note (`watch._notice`); `github.merge_base` names the files to the session that fixes them.
    A pull request the task opened from its own fork and moved into the repository is found in this device's journal (`watch.moved`, `Memory.own_forks`), not at GitHub.
  - Still read at GitHub by the watch for a covered link, only where the hub asks: while `text_due` (the hub's head, base, base tip or GitHub's `updated_at` moved since the last judgement), the watch also reads the pull request itself (`GET /pulls/{n}`, for title, text and author), the base tip and, when that tip is new, the rule (`CONTRIBUTING.md`) on it,
  and the changed files when the text key changed (P7).
  - Since ADR-2032 (#2442, hardened by #2326) that read of the pull request and its base tip comes from the round's batch query where the query of the identity's key holds it, the answer holds the title, the text and the changed file count, and the author is a user or a bot, else with REST as before (`pullbatch.want`, `pullbatch.pull` with `text`).
  - The link names its pull request to that query only once its identity is picked and its client exists, for that client's key alone; a link whose identity is ruled out names nothing.
  - Since #3054 the hub names its own judgement of a due title and text that keep the rule (`text_kept`, `agent_hub.contexts.watch_text`), which the device reports with no read; it reads GitHub only for a broken text and where the hub has no judgement.
  - Still read at GitHub as before: a link of another organization or of a repository the reader does not read.
    D-2 of ADR-1316, state of 2026-12-22 (contracts/changes/PR-LINK-PULLS.md): only its first part is built.
    The hub keeps the pull request of every link a device's involvement row or a member names (`hub.pr_link_pull`; the device's list of `GET /v1/device/core-repos` names every repository the installation reaches).
    It reads, with its own installation, whether one of a closed task's links ended (`agent_hub.pulls.linked`, job `pulls.linked`), so such a link leaves the open list.
    The watch of an open task's link of such a repository, its conflict, text, merge and reviews stay as they are (the device's reads above).
  - So `github/watch.py` keeps both entries of `P3.json` (its GitHub calls and the route): the guard counts a module once, and moving them to `P7.json` or `P9.json` would raise those files' counts (`test_runner_coordination_ceiling.py`); they go once D-2's reader covers every linked repository and P7 and P9 leave the module.
- **Branch keeper** (P9a, done, pull request #1965): `github/keeper.py` and `github/keeper_migrations.py`, which ran in the task `github_branch_keeper`, are gone with their GitHub reads and writes (the keeper's merges of a base, its conflict and migration notices, its merge round of every candidate).
  - Moved to: the hub, which only detects a conflict and instructs the responsible session (decision D-4, ADR-1088's order "fix merge conflicts"); the session makes every commit itself; the watch tells every watching session of a conflict in every live state (`github/watch.py`, P3).
  - The text of `github.merge`'s migration refusal, a session operation, stays on the device in `github/migration_note.py` (execution:session, it reads nothing); the stand-in of the background reads went to `github/stand_in.py`, the obligation's hand-over to `contexts/obligations.py` (`notify`), the tick to `github/events.py` (`TICK_S`).
  - Open, not done: the keeper's migration notice to an idle or suspended session (`keeper.TEXTS` `FINDINGS`, `BEHIND` and `NO_WORKFLOWS` at the base 647f014: the base took its migration number, or its migrations must be renamed) has no counterpart on the hub.
    The hub tells no session of a migration finding, which stays named only in the status `agent/migrations` (`ci/migrations.py`, P11a) and in the refusal of `github.merge` (`github/merge.py:796`).
    A separate pull request builds the notice on the hub.
- **Moved target** (P9b, done, pull request #1970): `github/moved_target.py`, which ran in the task `github_pr_watch` after the watch, is gone; the guest applies the hub's text rule (`agent_guest.moved_target`, decision D-5) and the hub decides and answers (`agent_hub.movedtarget`, notices of the kind `moved_target`, P4).
  - What stays on the device for it is delivery, `execution:session`: the runner fetches the hub's rule (`rules/moved_target.py`, `GET /v1/device/moved-target-rule`), hands it to the guests and carries the guest's match as the outbox audit `session.target_moved`.
  - The batch reads `github/pullbatch.py` stay in P9: the watch's reads of uncovered links use them.
  - Since ADR-2032 (#2442) the watch's read of a covered link's due title and text uses them too (`watch._hub_text`, `pullbatch.want`).
- **Early stop** (#2194, built on the hub from the start): the guest applies the hub's early-stop rule (`agent_guest.early_stop`) and the hub decides and continues the session (`agent_hub.earlystop`, notices of the kind `early_stop`).
  - What is on the device for it is delivery, `execution:session`: the runner fetches the hub's rule (`rules/early_stop.py`, `GET /v1/device/early-stop-rule`), hands it to the guests and carries the guest's early stop as the outbox audit `session.stopped_early`.
- **Repository overview** (P1, done): `github/overview.py`, `GET`/`POST /v1/device/repo-overview` and the hint `repo_overview`, retired by ADR-1137 section 9.
  - Moves to: nothing; deleted by pull request #1317, together with `runner_coordination/P1.json`.
- **Pull request state through a device** (P2, moved): the device request `github.pull_status` (`github/requests.py`, `github/pull_status.py`), asked through `GET /v1/me/devices?purpose=pull_status` by `src/agent_platform/pulls.py` and the web client.
  - Moved to: the hub's state (ADR-1137); `pr show`, `pr list` (also `--fresh`) and `pr fix-conflicts` read `GET /v1/orgs/{org}/pulls/summary`, `/pulls` and `/pulls/{owner}/{name}/{number}` (`src/agent_platform/pullstate.py`), the web client `web/src/core/pulls/hubState.ts`.
  - For a repository outside the core ones `pr show` and `pr list` read `GET /v1/orgs/{org}/pulls/states` as well (`ShownStates` in the same file); `pr fix-conflicts` does not.
  - The request kind, its handler `github/pull_status.py`, the purpose `pull_status` and `P2.json` are gone; rows stored before stay readable (`stored_request_kind`, contracts/changes/ADR-1316-P2.md).
- **Outcomes and obligations** (P8): `contexts/outcomes.py`, `contexts/obligations.py`, `POST /v1/device/pr-outcomes`, in the task `contexts`.
  - Moves to: the hub's state of merged pull requests.
  - First slice, compare first (pull request #2178): behind the switch `pr_outcomes_compare` (`src/agent_hub/features.json`) the hub's job `contexts.pr_outcomes_compare` derives the outcome of every covered link from `hub.core_pull`.
  - Covered is a link for which the watch serves its reader's state, from the watch's own parts (`watch.WATCHER`, `WATCHED_OPEN`, `PULL_STATE`; adopted links included, kept with their watching task).
  - One deliberate difference: only a link a session made (`pr_link.session_id`), because nothing books the outcome of a person's link.
  - It keeps that outcome beside the booked one with the kind of their difference (`agent_hub.tasks.hub_outcomes`, `hub.pr_link_outcome_compare`), compares a link once more when its task closes, and counts each new kind per day (`hub.pr_link_outcome_compare_day`).
  - It books nothing and changes nothing on the device, so `P8.json` keeps its entries.
  - Second slice, booking (pull request #2242): behind its own switch `pr_outcomes_book` the comparison's pass books the hub's outcome of a covered link of an open task whose kind is not `same` (`agent_hub.tasks.hub_booking`, `hub.pr_link_outcome_booking`), never over a booked merge the hub does not show.
  - The device's report stays the fallback for every link the hub has not booked; its item for a link the hub booked is counted per day as agreeing or differing (`hub.pr_link_outcome_report_day`), not written, until the pass writes that the link left coverage; then the report books it again, except over a merge the hub booked.
  - Since #2495 the pass books only from a reader's row read or reconciled at most `pulls.device_pull.FRESH_S` ago and not older than the booked outcome (`hub_outcomes.current`): a row behind GitHub books nothing over a booked end the hub saw after the row's read, nor over a reopen reported after its read once the comparison keeps the link.
  - The device still reports every link and still reads every link whose state the hub does not serve it (switch `rounds_from_hub`, pull request #2262), so `P8.json` keeps its entries.
  - Still open: the review facts at the merged head and the instruction of an obligation from the hub (the instruction as a notice of P4), the links of other repositories (D-2), and then the removal of the device's round.
- **Notices to sessions** (P4): the hub's route for its notices is built (`GET /v1/device/notices`, `POST /v1/device/notices/{id}`, hint `notice_now`; pull request #1333).
  - The device's task `notices` (`notices/delivery.py`) hands the hub's text unchanged into a session it runs and reports the outcome: delivery of the hub's order, so `execution:support`, like the delivery of the fix orders.
  - Moved: the notices of monitors to the hosted orchestrator; the hub writes their prompt, and `monitor/notices.py` with `PUT /v1/device/monitor/notices/{}` is gone.
  - Still on the device: the prompt of a monitor's wake (`monitor/wakes.py`, from the reconcile step `monitor`), which holds the run's sealed hits; the hub cannot read them, so it is to send the rule and the device only fills in the hits.
  - The device also writes these notices itself: the watch's `_told` (`github/watch.py` line 1637) with `automerge.tell_text` (`github/automerge.py` line 2139) and the device's own `NO_WORKFLOW`, `NOT_DISPATCHED` and `NOT_READY` (lines 275 to 279), and the watch's conflict notice (`watch._notice`); the keeper's `notice_of` left with P9a.
  - The guard lists a module once: `github/watch.py` and `github/automerge.py` carry several packages and are counted under their first (P3, P5), so these notices have no entry of their own in `P4.json`.
  - Moves to: the hub's notices; the auto-merge notices in their own pull request after #1325.
- **Approval gate** (P10): `github/approval_gate.py` with the legacy `agent_cli.a38_guard`, the check run `agent/approval`.
  - Moves to: a job in the hub process (decision D-3), writing the check run with the hub's write credential (decision D-1; its permissions for check runs are still open for the owner, and the move waits for them).
- **CI controller, coordination part** (P11a): `ci/controller.py`, `ci/github.py`, `ci/setup.py`, `ci/migrations.py`, `ci/attribution.py` and `ci/links.py` (`GET /v1/device/pr-links/{wg}/{epoch}/{tag}`), in the task `ci`.
  - What they do: polling of pull requests, the start rule, the Review 1 hold, the gate dispatch, `/agent-ci` orders, the status `agent/migrations`, release pull requests, statuses and the attribution of CI to tasks.
  - The side effects of session operations that serve coordination belong here as well: `pull_update.start_gate` (the gate dispatch) and the label `ci` of the platform's Review 1 (`comments.label_wanted`, `comments.add_label`), written by the company App through `labeller`, as are the labels of `github.update_pull_request` and the gate's dispatch where the author may not label.
  - Running a check itself stays `execution:CI`.
  - Moves to: the hub, writing its statuses, check runs and dispatches with the hub's write credential (decision D-1; its permissions for these writes are still open for the owner, and the move waits for them).
- **CI job queue** (P11b): the queue of CI jobs of the controller (WP-20 of ADR-820, E-78).
  - Moves to: the hub, which mints a short-lived read token for one repository per job for the job's CI VM only (decision D-6).
- **Leftovers** (P12): the App webhook audit of `github/budgets.py` (`read_apps`, in the task `github_budgets`) and the operator audit `github/operator_audit.py`.
  - The event feed `github/events.py` (`GET /v1/device/github-events`, the hint `github_events`) and its wake-ups of the watch's tick and the gate.
  - The mode drivers `modes/drivers.py` (`PUT /v1/device/tasks/{}/modes/{}/driver`, the step `mode_drivers`, WP-12 of ADR-820).
  - The Telegram bridge `telegram/` (`PUT /v1/device/telegram/{}`, the request `telegram.link`, the step `telegram`, WP-34).
    Not part of it: the request `telegram.message` and `POST /v1/device/telegram/{}/inbox` (ADR-5556, class `credential`).
    The device sends a text with the bot token only it opens, and seals an incoming message to the key of the person's agent so that the hub cannot read it.
  - Moves to: the hub.

## Hub routes that serve only coordination

The routes in the form the guard scans them (every field `{}`), except where a module names a template.

| Route | Package |
|---|---|
| `GET`/`POST /v1/device/pr-watch` | P3 |
| `POST /v1/device/auto-merge-attempts` | P6 |
| `POST /v1/device/pr-outcomes` | P8 |
| `GET /v1/device/github-events` | P12 |
| `GET /v1/device/pr-links/{wg}/{epoch}/{tag}` (the CI controller's lookup) | P11a |
| `PUT /v1/device/tasks/{}/modes/{}/driver` | P12 |
| `PUT /v1/device/telegram/{}` | P12 |

## Modules that call GitHub

Every module the guard finds (a GitHub API path, a GraphQL call or an identity client), below `src/agent_runner` unless it names `agent_cli`.

| Module | Class |
|---|---|
| `github/watch.py` | P3 |
| `github/automerge.py` | P5 |
| `github/pull_text.py` | P7 |
| `github/pullbatch.py` | P9 |
| `contexts/outcomes.py`, `contexts/obligations.py` | P8 |
| `github/approval_gate.py`, `agent_cli.a38_guard` | P10 |
| `ci/github.py`, `ci/setup.py` | P11a |
| `github/budgets.py`, `github/events.py` | P12 |
| `ci/repos.py` (configuration paths only) | execution:CI |
| `github/app.py`, `github/device_flow.py` | credential |
| `github/client.py`, `github/ops.py`, `github/quota.py`, `github/objects.py`, `github/gitdata.py` | execution:support |
| `agent_cli.a38_review`, `agent_cli.readme_only` (the A38 check of `github.comment`) | execution:session |
| the other 31 modules of `github/` and `skills/fetch.py` | execution:session (session operations) |

## Work packages

Each package is its own pull request: it moves its items to the hub, removes their entries from its own file `runner_coordination/<package>.json` and lowers that file's `ceiling`.

- **P1** (done, pull request #1317) Delete the device reader of ADR-1035: `github/overview.py`, the task `github_repo_overview`, the hint `repo_overview` and `/v1/device/repo-overview`; its file `P1.json` is gone with its last entry.
- **P2** (done, pull request #1318) `pr show`, `pr list --fresh` and `pr fix-conflicts` answer from the hub's state, also for a kept conflict; the request kind `github.pull_status` is gone, and with its last entries the file `P2.json`.
- **P3** The watch's state comes from the hub's reader of ADR-1137: `github/watch.py`, `/v1/device/pr-watch`.
  Done for the core repositories (pull request #1968, "Pull request watch" above); the entries stay until the reader covers every linked repository (D-2) and P7 and P9 have left the module.
- **P4** One route for orders from the hub to a session; the hub writes every notice: the route and the notices of monitors are done (#1333); left are the wake prompt of the step `monitor`, the watch's `_told` with `automerge.tell_text` and its `NO_WORKFLOW`, `NOT_DISPATCHED` and `NOT_READY` (after #1325), and the watch's conflict notice (the keeper's `notice_of` left with P9a).
- **P5** The auto-merge facts are read on the hub, with every read error shown with GitHub's error and the quota (`github/automerge.py`).
- **P6** The auto-merge is carried out on the hub (`/v1/device/auto-merge-attempts`), with the hub's write credential and `criteria` checked right before the merge call (D-7); the owner decided D-1 for it on 2026-12-18, and ADR-1660 builds the hub's merge executor on the shared credential provider of DFX Agent's one App (settled on 2026-12-19).
  The merge itself left the device with WP-29a (2026-12-21, RG-04): the hub orders no device to merge; the route stays for the outcomes of attempts a device held before it, and the Ready marking and the dispatch remain for P6.
- **P7** The pull request text rule runs on the hub (`github/pull_text.py`).
- **P8** Outcomes and obligations come from the hub's state (`contexts/outcomes.py`, `contexts/obligations.py`, the coordination of the task `contexts`).
- **P9** Branch keeper and moved-target check run on the hub, as D-4 and D-5 decided.
  P9a done (pull request #1965): the branch keeper, `github/keeper.py`, `github/keeper_migrations.py` and the task `github_branch_keeper` are gone; the hub detects and instructs (ADR-1088), the watch tells.
  The keeper's migration notice to a session is dropped and open (no hub counterpart yet, "Branch keeper" above); `P9.json` keeps the task `github_pr_watch` (the watch) and `github/pullbatch.py`.
  P9b done (pull request #1970): the moved-target check, `github/moved_target.py`, is gone; the guest applies the hub's text rule and the hub decides and answers.
- **P10** The approval gate runs as a job of the hub (the task `github_approval_gate`, `agent_cli.a38_guard`), as D-3 decided; it waits for the owner's decision of D-1 for check runs (the merge executor's writer writes only merges).
- **P11a** The coordination part of the CI controller moves to the hub: `ci/controller.py`, `ci/github.py`, `ci/setup.py`, `ci/migrations.py`, `ci/attribution.py`, `ci/links.py`, `start_gate`, `add_label`, `labeller`
  (the company App as writer of the label `ci` of a Review 1, of the requested label difference label by label where the session's account may not label, and of the gate's dispatch),
  with the hub's write credential; it waits for the owner's decision of D-1 for these writes (the merge executor's writer writes only merges).
- **P11b** The CI job queue lives on the hub (WP-20, E-78), with a read token per job as D-6 decided.
  Image builds are the exception of [ADR-538](adr/538-a-runner-is-only-hardware.md) section 4c: the hub runs their loop and queue and orders the build VM, and the build VM gets no token - the central executor fetches the code and pushes.
  `ci/publish.py`, the check and the push of an image archive, is no coordination: it moves to the central executor's registry calls, a credential function, and waits for no decision D-1 (ADR-538 section 4c point 5).
- **P12** The leftovers: App webhook alarms (`github_budgets`), the event feed, the operator audit, WP-12 (`mode_drivers`) and WP-34 (the Telegram bridge).

## Limits of the guard

- The guard lists a GitHub caller by module, not by function: a module whose main role is a session operation is `execution:session` even where one of its functions serves coordination (`pull_update.start_gate`, `comments.add_label`); the items above name them, and the review finds them.
- A module that calls GitHub only through a helper of another module is found through its task, step, hint, route or the helper's module, not by its own name.
- The registries name what the runner runs; work that a registered task or step starts inside itself is found only through its routes and GitHub calls.
- The scan is a net, not a proof (`REVIEW.md`, "Hub work runs only on the hub").
