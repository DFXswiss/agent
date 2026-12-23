# Runner logic inventory: additions for device code develop changed up to ceded4c

Every hunk of the diff ffdd2a3..ceded4c of the device packages (`src/agent_runner`, `src/agent_guest`; `src/agent_cli` is unchanged) was read: 35 files.
Thirteen pull requests in that range touch them. #808 (GitHub webhooks into the hub, ADR-798) and #838 (its sealed fields) add the new modules `github/events.py` and `github/hints.py`:
the device reads the hub's event feed, judges an owner's hooks live and decides what an event invalidates (DW-02), and a waiting `github.get_checks` reads by that (DW-03). #817 ranks waiting CI heads by release rule,
title and label (DW-01). #816 confirms a fork's conflict on the current base tip and lets the device conclude from its own rows that a fork's pull request was moved (DW-04). #852 skips checkpoint uploads by a limit the hub named once (DW-05).
The rest extend existing items or decide nothing: #834 gives a CI check the loss bound of test runs (MQ-09); #846 the guest's default wait of 30 s (AG-01); #851 no draft notice to a subagent (GU-22); #844 `brief` by default (GB-25); #759 keeps a stopped work VM and its disk while the volume is away instead of deleting it (WV-22, an interlock on the device's own disk);
#815 gives the hub client two lanes, a deadline per attempt and a rebuild of a stuck pool (transport, `not-decisions.json`); #832 lets the guest's tools take an object as JSON text (format); #837 renames a migration.
Line numbers refer to ceded4c, except those in modules the pull request of the ADR-072 addendum of 2026-12-12 changed, which refer to its head (see the inventory's status line).

## Modules

`src/agent_runner/github/events.py` | DW-02, DW-03
`src/agent_runner/github/hints.py` | none - routes the content-free hint `github_events` to the feed task
`src/agent_runner/github/quota.py` | DW-02
`src/agent_runner/github/client.py` | DW-02
`src/agent_runner/github/merge.py` | DW-03
`src/agent_runner/github/watch.py` | DW-04
`src/agent_runner/ci/controller.py` | DW-01
`src/agent_runner/ci/github.py` | DW-01
`src/agent_runner/ci/area.py` | MQ-09
`src/agent_runner/contexts/checkpoint.py` | DW-05
`src/agent_runner/contexts/env.py` | DW-05

## Items

### DW-01  The CI controller ranks waiting heads by release rule, title and label
- where: `src/agent_runner/ci/controller.py` `PRIORITY_RELEASE`, `PRIORITY_UNBLOCKS`, `PRIORITY_OTHER` (163), `UNBLOCKS_LABEL` (165), `UNBLOCKS_TITLE` (166), `priority_of` (170), `Head.order` (288), `Controller.advance` (830-856), `Controller._advance_runs` (858-874), `Controller._review` (877), `Controller._start` (909);
  `src/agent_runner/ci/github.py` `Pull.title`, `Pull.labels` (103-106), `_labels` (109)
- names: `agent_runner.ci.controller:priority_of`, `agent_runner.ci.controller:PRIORITY_RELEASE`, `agent_runner.ci.controller:PRIORITY_UNBLOCKS`, `agent_runner.ci.controller:PRIORITY_OTHER`, `agent_runner.ci.controller:UNBLOCKS_LABEL`, `agent_runner.ci.controller:UNBLOCKS_TITLE`, `agent_runner.ci.controller:Head.order`
- kind: rank, schedule, policy-check
- decides: the order in which reviewed heads take free CI room: a release-rule head first, then a head whose title starts with "Unblocks develop" or that carries the label `unblocks-develop`, then every other head; within a rank, the head whose Review 1 comment this controller found first; once a head finds no room, no later head starts in that tick.
- inputs: the controller's release rules (MQ-02), the pull request's title and labels as GitHub returns them, the controller's clock when it found the Review 1 comment.
- hub knows today: nothing of the queue or the rank; it gets the audit `ci.job` and the outcomes.
- two devices differ: each pool device ranks only its own heads by its own clock, and a restart sets `reviewed_at` again, so the same head waits on one device and starts at once on another.
- verdict: moves
- why: a rank on the local queue of MQ-08; the central side that holds the open heads (MQ-01) chooses which job a device gets next, and classing a pull request by its title is a policy decided in one place.
- adr538: P4 (the controller's GitHub reads)
- risk: medium

### DW-02  The device reads the hub's GitHub event feed, judges an owner's hooks live, and decides what an event invalidates
- where: `src/agent_runner/github/events.py` `PULL_S` (74), `LIVE_S` (75), `REFUSED_S` (76), `KEEPER_MIN_S` (77), `apply` (150), `opens` (209), `route` (217), `pull` (248), `run` (306), `keeper_pause` (318); `src/agent_runner/github/quota.py` `ResponseCache.set_live` (479), `ResponseCache.is_live` (484), `ResponseCache.touch` (466); `src/agent_runner/github/client.py` `GitHubClient._fresh` (577)
- names: `agent_runner.github.events:PULL_S`, `agent_runner.github.events:LIVE_S`, `agent_runner.github.events:REFUSED_S`, `agent_runner.github.events:KEEPER_MIN_S`, `agent_runner.github.events:apply`, `agent_runner.github.events:route`, `agent_runner.github.events:opens`, `agent_runner.github.events:pull`, `agent_runner.github.events:run`, `agent_runner.github.events:keeper_pause`,
  `agent_runner.github.quota:ResponseCache.set_live`, `agent_runner.github.quota:ResponseCache.is_live`
- kind: schedule, retry-policy, threshold, local-state, policy-check
- decides: that the feed is read on every hint and at least every 60 s, from the feed's current end at a daemon's first read, and not for 3600 s after a `403`; that an owner's hooks count as live for 180 s after an answer, only while this device holds the key of the epoch the hub names and every event of that answer opened (then the fresh windows of GB-29 grow to 600 s);
  which kept answers an event ends (a `push` all of the repository, a failed or new check event the commit's checks, a successful or running one nothing); and that a `push` or `pull_request` starts the conflict watch's next tick early (the keeper's round until ADR-1316 P9a), at least 15 s after the event (GB-40).
  Since 2026-12-23 (#2272) a `push` no longer ends the repository's own answer (`GET /repos/{r}`).
- inputs: the hub's feed answers (`events`, `hooks` with `delivered_at`, `epoch`), the platform key rows of this device, the daemon's clock and memory.
- hub knows today: every delivery and whose hooks GitHub delivered to; not which owners this device counts as live or what it invalidated.
- two devices differ: a device without the epoch key or with an older release is never live and keeps the short windows; a device that missed a hint reads up to 60 s later; each daemon has its own liveness, so two devices answer the same checks with different staleness.
- verdict: removed
- why: once the central executor makes every GitHub call (P4) and holds the one answer cache per account (WP-30), the hub hands its webhook events to that cache directly; no device reads a feed, judges liveness or invalidates, and the hub knows liveness from `delivered_at` already.
- adr538: P4
- risk: medium

### DW-03  How long a waiting `github.get_checks` waits between reads, and when "no checks" is final
- where: `src/agent_runner/github/merge.py` `get_checks` (207-246), `_read_checks` (249), `_draining` (199); `src/agent_runner/github/events.py` `fallback_s` (327), `DRAIN_CHECK_S` (78), `wait` (357), `generation` (334), `sha_generation` (341)
- names: `agent_runner.github.merge:get_checks`, `agent_runner.github.events:fallback_s`, `agent_runner.github.events:DRAIN_CHECK_S`, `agent_runner.github.events:wait`
- kind: schedule, threshold, fallback, measure-decide
- decides: that a waiting `get_checks` reads the checks again after an event of the commit or else after 600 s while the owner is live and 60 s otherwise; that one wait lasts at most 30 s, so a planned restart's drain ends it; that a branch's wait follows a new head when a later read names another commit;
  and that a commit without checks is `no_checks` only after one read made after the fallback time.
- inputs: the operation's `wait_seconds`, the events and liveness of DW-02, the drain flag in `runner.sync_state`, the device's clock.
- hub knows today: the operation and its result (`waited_seconds`, `wait_ended`); not the read cadence.
- two devices differ: a live device reads a pending head once in ten minutes, another every minute; when an event is lost, the same wait ends `no_checks` or `finished` at different times.
- verdict: moves
- why: the waiting operation runs where the GitHub calls run (the central executor, P4), and its read cadence follows the account's one cache and the hub's events; the device does not wait on GitHub.
- adr538: P4
- risk: low

### DW-04  The device decides from its own operation rows that a fork's pull request was moved into the repository
- where: `src/agent_runner/github/watch.py` `moved` (485), `MOVED` (478), `own_forks` (1788), used by `_hub_conflict` (1124) and `_github_round` (1213) (the branch keeper's `moved` until ADR-1316 P9a)
- names: `agent_runner.github.watch:moved`, `agent_runner.github.watch:MOVED`, `agent_runner.github.watch:own_forks`
- kind: local-state, policy-check
- decides: that the conflict of a pull request from a fork is no longer told (the link is reported `checking`) once this device holds a succeeded `github.create_branch` of the task in the repository itself at the pull request's head commit; a new head counts as the old pull request again.
- inputs: `runner.operation` and `runner.session` of this device, GitHub's head commit.
- hub knows today: the task's operations and its pull-request links, not this conclusion; it receives `checking` for the link.
- two devices differ: the `create_branch` row exists only on the device that ran it, so after a move another device tells the conflict again and asks for the move the task already made.
- verdict: moves
- why: the hub holds the task's operations and links and decides which pull request of a task is current and whom to tell (GB-46, GB-47); the device hands over a notice when it is ordered to.
- adr538: none
- risk: low

### DW-05  The device skips a session's checkpoint upload by a limit an earlier refusal named
- where: `src/agent_runner/contexts/checkpoint.py` `_object_limit` (267), `Checkpointer.upload` (648-656), `Checkpointer._send` (658-696); `src/agent_runner/contexts/env.py` `ContextEnv.object_limits` (63)
- names: `agent_runner.contexts.checkpoint:_object_limit`, `agent_runner.contexts.env:ContextEnv.object_limits`
- kind: admit, local-state, fallback
- decides: that after a `quota_exceeded` of scope `object` naming `detail.quota.limit`, every later checkpoint of the same session with a larger sealed size is not sent and ends `refused` (`upload_skipped`), staying only on this device; the first oversized checkpoint of every other session is still sent.
- inputs: the hub's refusal detail, the object's sealed size, a dictionary in the daemon's memory.
- hub knows today: the limit itself and the first refusal; not the skipped uploads.
- two devices differ: the limit lives in one daemon's memory, so after a restart or a move the next checkpoint is sent again and refused again.
- verdict: moves
- why: the object limit is the hub's figure; it comes with the desired state like the size limits of CT-03, so every device applies it from the first checkpoint and reports a skip as a visible refusal; a remembered refusal is a local inference, as in CT-12.
- adr538: none
- risk: low

## Existing items the range extends

- MQ-09 (moves, WP-20): `agent_runner.ci.area:LOST_S` (109), the loss bound of test runs (`testrun.LOST_SECONDS`, WV-27) taken over for CI: a check counts as lost only after 900 s without an answer (`Area._unanswered` 582).
- GB-29 (moves, WP-30): `agent_runner.github.quota:FRESH_LIVE_S` (102), the 600 s fresh window while the owner is live (`fresh_for`, 205).
- AG-01 (moves, WP-10): `agent_guest.mcp_tools._forward.__init__:DEFAULT_WAIT_SECONDS` (49); `get_operation` and `get_subagent_result` wait 30 s when the call names no wait.
- MQ-10 (stays): `Area._unanswered` also ends a check at once on cancel, used-up credit, a job the VM forgot or a VM row no longer `running`.
- GA-43 (removed, WP-28), GB-45 (moves, WP-28): a fork's conflict was confirmed by the keeper's merge of the current base tip until the keeper left with ADR-1316 P9a; `dirty` with `mergeable` null is no conflict.
- GU-22 (moves): a subagent is never told to open the draft (`draftpr.subagent`).
- GB-25 (moves, WP-27): `brief` is the default of `github.get_pull_request`.
- WV-22 (stays): a stopped work VM whose start failed, and a pool entry or stopped VM that would make room, are not deleted while the volume of the slot homes is away (`WorkVms.instance_held`, `_resume_held`, `_stopped_again`, `NOT_RESUMED`); the device refuses with `workvm_unavailable` instead.
- `agent_runner.github.quota:Meter.fallback` and `ResponseCache.fallback` only count reads for the meter and decide nothing (`format` in `not-decisions.json`); the constants of `sync/http.py` (#815) are deadlines, probes and the rebuild of the hub connection (`transport`).
