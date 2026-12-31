"""The working mode `coordinator` (ADR-1417): the hub runs the pull-request process of a task as a static state machine
and gives the task's session one bounded job per pull request at a time, those of several pull requests in parallel.

- `machine`: the state machine, a pure function of the hub's facts and the stored driver state.
- `texts`: the text of every job, written by the hub.
- `store`: the facts it reads (ADR-1137's pull request state, the task's main session) and the driver state it keeps in
  `hub.task_mode.driver_state`.
- `jobs`: the jobs `coordinator.sweep`, every task once a minute, and `coordinator.step`, the tasks an event noted
  (`noted`, `signals`); `passes`: how long their passes take.
- `withdraw`: the job `coordinator.withdraw`, which ends the modes the hub switched on once it leads the workgroup no
  more.
- `basemerge`: the files both sides of a conflicting head changed, read by the hub's pull reader and named in the
  conflict job (ADR-1469; switch `coordinator_base_merge`).

The jobs reach the session through the hub's notices (`agent_hub.notices.coordinator`, ADR-1316 P4).
"""
