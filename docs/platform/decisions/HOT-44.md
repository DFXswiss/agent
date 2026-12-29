# HOT-44 – Decisions

The hub refused session transitions of the runner (`runner.sync item_rejected item_kind=session_transition
error=request_invalid`), so the web showed wrong states and tasks looked stuck.
Contract changes:
`contracts/changes/HOT-44.md`.

1. **Cause.**
   Hub and runner had two independent rule sets for the session state machine, and
   `contracts/enums/session-states.json` held a third one that no code read.
   Being on the same stand did not help:
   the difference was in the code of that stand.
   The runner (`sessions.records.allowed`) accepts every live state
   (`working`, `idle`, `suspended`, `resuming`, `stopping`, `stopped`, `failed`) from every state that is neither final
   nor `stopping`, and writes the transition into its outbox.
   The hub (`sessions.derive.step`) allowed among the live
   states only `working` → `idle`, `idle` → `working`/`suspended`, `suspended` → `resuming`, `resuming` →
   `working`/`suspended`, and from the start chain only forward or to `working`.
   Every other transition the runner
   wrote was refused with `request_invalid`, among them:
   - `working` → `suspended`: the credit pause (`billing.pause._pause`) and the model quota pause
     (`model.fallback.suspend`) interrupt a running turn and write `suspended` directly - the regular path of both;
   - `prompt_delivering`/`resuming` → `idle`, `suspended` → `working`/`idle`, `idle`/`working` → `resuming` and a start
     state → `idle`/`suspended`: guest `session.state` records the journal loop passes on (`records.advance`).
     The HOT-25 path already avoided the gap by hand (`working` → `idle` → `suspended`, "the only way the hub leads to
     `suspended`"); the other writers did not.
     The refused item also did not set `session.vm_id` (only an applied
     transition does), so such a session could stay without VM at the hub.
     The runner log named neither the states nor
     the hub's view, so the refusals could not be told apart.
2. **One table.**
   The runner's rules are the table: the runner reports what happened on its device, and refusing it
   does not undo it.
   The hub's `TRANSITIONS` and the contract table now equal `records.allowed` for every pair of
   states, checked by `tests/platform/contracts/test_session_transitions.py` (fails on the old stand).
   The guards that
   matter stay: the start chain never goes back, `stopping` only ends, `stopped`/`failed` are final.
3. **A refusal never leaves the hub wrong for good.**
   After a refused `session_transition` the runner reports the
   session's full current state from its own row as a new `session_transition` with `resync: true`
   (`agent_runner.sync.resync`): the refused body again when it still names the current state (reason, wait and model
   fields kept), otherwise the current state with the device time and its VM, model and conversation fields.
   The hub
   takes it from every state that has not begun to end (`derive.resync_step`); `stopping` (often set by the hub itself
   when a task closes, it must reach the runner) and the final states keep their rules.
   No report for a refused report
   (no loop), for a session that ended here (its final transition is in the outbox and the hub takes it from every
   state that has not ended) or for an unknown session; one report per session and push.
   Amended on 2026-12-29 for a transition that names null for its model or version (`contracts/changes/TRANSITION-RESETS.md`): a final one goes again without the null after a refusal that names no `state` and after `replayed`, and the acknowledgement and the item that follows are stored in one transaction.
   The report takes model, access and version from the session and its golden image, not from the refused body.
   One exception stays: a live state without a null whose refusal is lost and that is sent again stays wrong at the hub until the session's next change of state.
   Chosen over a record of open outcomes, because the repeated end is no change at a hub that has it, works with every released hub and needs no new table.
4. **Reason in the log, without content.**
   The hub names its state of the session in the rejected result (`state`) and
   logs `session transition refused device_id=… origin_seq=… from=… to=… code=…`.
   The runner logs
   `runner.sync item_rejected origin_seq=… item_kind=session_transition error=<code> from=<hub state> to=<state>`
   (states of the closed list, otherwise `unknown`), and `runner.sync resync session_id=… state=…` /
   `resync_skipped` / `resync_failed`.
5. **Alert.**
   Every rejected item counts in `agent_runner_device_outbox_rejected_total` and raises the log line
   `runner.alert session_transition_rejected …` or `runner.alert outbox_item_rejected …`; the Grafana rule
   `agent-runner-outbox-rejected` (warning) fires when the counter rose within 15 minutes.
6. **Not changed.**
   The single `audit` item rejected on 01.12. is another class (an audit row the hub refuses for its
   content, see HOT-41); it is now logged with the same counter and alert, its cause is not part of this change.
