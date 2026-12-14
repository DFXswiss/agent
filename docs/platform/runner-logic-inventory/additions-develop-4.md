# Runner logic inventory: additions for device code develop changed up to 20cb08e

Every hunk of the diff ceded4c..20cb08e of the device packages (`src/agent_runner`, `src/agent_guest`; `src/agent_cli` is unchanged) was read: 30 files, one of them a migration of the runner's store.
Three pull requests touch them. #675 (ADR-631 step 4) lets the hub place the child of a `subagent.request` on another device with room: the hub decides the placement (`child_elsewhere`) and lists the child and its instructions, and both devices carry that out (the new modules `subagents/remote.py`, `subagents/consumers.py` and `subagents/texts.py`);
the child's device still fails a child by time limits of its own when the parent's request does not arrive (DX-01), and a child placed for a parent on another device takes the binding the hub lists for it (DV-05). #857 lets a checkpoint leave out the git bundles of `github.bundle` (CT-08). #561 changes only the mechanics of the guest's sandbox probe and its hooks.
Line numbers refer to 20cb08e.

## Modules

`src/agent_runner/subagents/remote.py` | AR-04, AS-01, DV-05, DX-01, MI-19, SE-15, SE-37, SE-40, SE-53, SE-54, SE-56
`src/agent_runner/subagents/consumers.py` | none - registers the inbox consumer of the subagent area
`src/agent_runner/subagents/texts.py` | none - message texts shared by the subagent modules

## Items

### DX-01  The device of a child placed for a parent on another device fails the child by its own time limits when the request does not arrive
- where: `src/agent_runner/subagents/remote.py` `PARAMS_WAIT_S` (154), `PARAMS_CEILING_S` (161), `MISSING_CODE` (150), `Remote._start` (909-911, 947-948), `Remote._overdue` (987-997), `Remote._late` (999), `Remote._deliver` (1027-1039); `src/agent_runner/subagents/controller.py` `Subagents.orphan` (944)
- names: `agent_runner.subagents.remote:PARAMS_WAIT_S`, `agent_runner.subagents.remote:PARAMS_CEILING_S`, `agent_runner.subagents.remote:MISSING_CODE`, `agent_runner.subagents.remote:Remote._late`, `agent_runner.subagents.remote:Remote._overdue`
- kind: threshold, admit, retry-policy, local-state
- decides: that a child the hub placed on this device is failed `agent_start_failed` (which releases the hub's booking and fails the parent's `subagent.request`) when the parent's sealed request has not arrived 600 s after a pull drained the workgroup's scope, or 3600 s after the device first saw the child;
  that a further instruction whose params did not arrive within the same bounds is refused with `timeout`; that a hand-over to the child that failed with a retryable error is tried again at the next reconcile (`Remote._deliver`, 1062-1063); and that a child the hub still lists `requested` is started again at the next reconcile (`Remote._start`, 947-948).
- inputs: the hub's listing of the child and its instructions, the inbox's pull progress, the daemon's clock and memory.
- hub knows today: the placement, the child's failure and the refusal; its own watchdog bound for a session that does not move (`agent_hub.failover.watchdog`, 600 s), not the device's clocks.
- two devices differ: the clocks live in one daemon's memory and start at its first sight, so after a restart the wait begins again; a device whose inbox drains late fails the same child later than another.
- verdict: moves
- why: the hub placed the child and holds the booking; it knows when it listed the request and decides when a placement failed, as its watchdog does for a session that does not move; the device reports that the params are missing and fails the child when the hub orders it.
- adr538: P7 (the sealed request)
- risk: low

## Existing items the range extends

- MI-19 (stays): `agent_runner.subagents.remote:KEEP_PARAMS` (137) keeps the `operation.params` events of other devices for the window of the received prompt events (`prompts.retention.RETAIN_S`), never one the hub still lists; the device's own store pruning.
- DV-05 (moves, WP-07): a child placed here for a parent on another device, whose request names no model, starts bound to the binding the hub lists for it (`Remote._start`, 900-917), not to a local row of its parent.
- DV-05 (moves, WP-07), further: the child's device decides from its own store (no `runner.session` row of the parent) that the parent runs on another device, and only then writes the start and end marks of an instruction's turn (`_parent_elsewhere` 367-369, `mark_accepted` 336, `mark_ended` 348), which close the turn and choose the result on the parent's device;
  the hub lists this as `parent_elsewhere`.
- SE-53, SE-37 (moves, WP-SUB): when the sealed request names a model, the device drops the binding the hub listed and starts the child with that model as a required model (`Remote._start` 913-917, `prompts.resume:requested`), and does the same at a resume from the request it kept (`prompts.resume:child_model`, `instructions.requested_model`).
- AS-01 (moves, WP-07): the parent's device chooses which message of a remote child is an instruction's result by a rule of its own for such a child:
  the outputs between the instruction's start mark and the next one, the run after its end mark, the cut at `turn_ceiling`, and the child's newest message when no mark names the instruction (`remote.turn_message` 440-485, `remote.final_text` 422-437, `results.text_of`).
- SE-40 (moves, WP-08): the target checks of `subagent.instruct`, `subagent.stop` and `get_subagent_result` refuse `not_found` for a remote child from the device's own `runner.remote_child` row (parent, task, an ending state): `target_checks._target`, `Remote._own` (611-613), `Remote.stop` (651-656), `Remote.view` (850-853).
- CT-08 (moves, WP-11): a checkpoint leaves out the git bundles of `github.bundle` under `bundles/` (`gitpart.bundle_dir`, `BUNDLE_FILE`), and the restore names them to fetch again (`restore`).
- AR-04 (moves, WP-07): a remote child is watched like a local one: its kept events are dropped an hour after its end (`MAX_ENDED_AGE` (142), `Remote.reconcile` 686-694; then `get_subagent_result` answers its final state with an empty `final_text`), and a daemon that starts pings again within `store.RECENT_S` (`Remote._restore`, 758-770).
- SE-56 (moves, WP-07): the turn ends and the end of a remote child settle with the controller's `SETTLE_S` and `SETTLE_MAX_S` (`Remote._settled` 810-827, `Remote._end_settled` 795-808).
- SE-15 (moves, WP-07): `Remote.reconcile` (676) leaves a remote child the hub does not list yet alone for `FRESH_S` after its creation (`created_at`), then records it `stopped`, and `Remote.report_jobs` (953, the check at 975) sends its jobs report again after it; `Subagents.orphan` (`controller.py` 944) replaces the `_orphan` SE-15 names and is now also called from `Remote._overdue` (DX-01).
- SE-54 (removed, WP-07): `store.counts` now counts the `runner.remote_child` rows in the device's own pre-check of the subagent limits.
- MQ-37 (moves, WP-22): when `model.retry` gives up a turn of a child, it ends the turn first (`instructions.turn_ended`).
