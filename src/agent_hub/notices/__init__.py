"""The hub's notices to sessions: the hub writes every text, the device only hands it to its own session (ADR-1316
work package P4; rule E-88).

One route for every kind of notice (`routes`, `03-api.md` section 6.1, `contracts/changes/PR-HUB-NOTICES.md`):

- `GET /v1/device/notices` (`device:any`): every open notice the calling device is to hand to a session it runs, each
  `{id, kind, session_id, prompt_id, text, line, covers}`: `text` is the hub's text of the prompt, `line` the hub's
  sender line shown with it, `prompt_id` the prompt's ID (the same for every hand-over of the same notice to the same
  session, so the guest takes it once), `covers` the IDs of the stored notices the one prompt carries, for the kind
  `pull` followed by the marks of the refused rows its text names or counts (`pull`). `shared` true marks a notice that
  may share its turn with others (`routes._shared`, ADR-5761). The device writes no text and
  decides nothing: it hands `text` unchanged and reports the outcome.
- `POST /v1/device/notices/{id}` (`device:any`): `{kind, outcome, session_id, covers}` with `outcome` `delivered`,
  `held` (the session cannot take a prompt now: nothing changes, the notice is listed again) or `refused` (the guest
  refused the prompt; with its `code`), answering `{state}`.
- The hub sends the content-free hint `notice_now` to the device that is to hand a notice when it orders one.

The kinds (`KINDS`), each a module of this package with `listed` and `outcome`:

- `monitor` (`monitor`): the notices of monitors to their owner's hosted orchestrator (ADR-940 section 7, stored in
  `hub.monitor_notice` by `agent_hub.monitorops.notices`), one prompt per orchestrator session; before P4 the device
  wrote their text (`agent_runner.monitor.notices`).
- `coordinator` (`coordinator`): the jobs of the working mode `coordinator` to the task's own main session, also
  in its running turn (ADR-1417 section 5, ADR-3486, stored in `hub.task_mode.driver_state` by
  `agent_hub.coordinator.store`), one prompt per session with every due job.
- `pull` (`pull`): the notices of the guard of open pull requests to the newest main session of the responsible task
  once its turn has ended (ADR-1517, stored in `hub.core_pull_order` by `agent_hub.openpulls.store`), one prompt per
  order; listed only while the switch `open_pull_guard` is on.
- `supervision` (`supervision`): the wakes of the hub's supervision of unfinished pull request work to the task's own
  main session once its turn has ended (ADR-1490 section 3, stored in `hub.task_supervision` by
  `agent_hub.supervision.store`), one prompt per wake. The same kind carries the continuations of a main session the
  model provider refused (`model_wake`, ADR-4686, stored in `hub.model_wake` by `agent_hub.sessions.model_wake`).
- `moved_target` (`moved_target`): the answers of the moved-target check to a main session that ended its turn with a
  moved target branch as its reason (ADR-497, ADR-1316 P9b decision D-5, stored in `hub.moved_target_event` by
  `agent_hub.movedtarget.store`), one prompt per case; listed only to a runner of
  `moved_target.MOVED_TARGET_RUNNER` (20) or later.
- `early_stop` (`early_stop`): the continuations of the early-stop check to a main session that ended its turn with a
  question in plain text, an announced next step or open work it can do itself (pull request #2194, stored in
  `hub.early_stop_event` by `agent_hub.earlystop.store`), one prompt per case; listed only while the switch
  `work_through` is on and only to the device that reported the case, whose runner carries the kind.
"""
