# COORDINATOR-DEFAULT – the working mode coordinator as the chosen default of a new task

The owner's order of 2026-12-21, verbatim: "Turn the mode on for every task by default".
The decision is recorded in [ADR-1417](../../docs/platform/adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "The chosen default", in [ADR-098](../../docs/platform/adr/098-working-modes.md) sections 2 and 3, and in the addendum of 2026-12-21 to [KONZEPT E-32](../../docs/platform/KONZEPT.md#e-32), which it amends for this one mode.

Additive contract change (ADR-027 section 3) behind the feature switch `coordinator_default` (`src/agent_hub/features.json`, ADR-906 section 11).
While the switch is off the web client behaves exactly as before.
The agent tool creates the same tasks as before, with one more request: `task create` reads the switch also while it is off, unless `--no-coordinator` is given.

## API

- `GET /v1/config`: `features.coordinator_default` (`api/config.response.json`).
- No route or request changes: a mode chosen with a new task is the existing `modes` of `POST /v1/tasks`, switched on as the person's choice with the ways `web` and `tool` (ADR-098 section 3).
- The task row's entry of the mode `coordinator` in `modes` names how many pull requests the hub handed back (`handed_back`, a count, `common.json#/$defs/task_mode`), absent while there is none.
- The audit `task.mode_driver` takes the job `hand_back` and the reason `not_coordinated` (`audit/task.mode_driver.json`); their rows name no head and no number.

## Hub

- The hub only publishes the switch; it chooses no mode for anybody (ADR-098 section 2).
- It refuses a mode named by an agent that acts as a platform session, as before (`mode_needs_instruction`, `agent_hub.modes.choice.person_choice`): the refused creation leaves no task (`tests/platform/hub/modes/test_routes.py`).
- A pull request a task in the mode opened or took over that the hub does not coordinate gets exactly one job `hand_back` with the reason `not_coordinated` (`agent_hub.coordinator.machine.hand_back`, ADR-1417 addendum "The chosen default").
  The case is the device's involvement row of the task (`hub.pr_involvement`, role `created` or `adopted`) whose pull request has no link, since the hub writes links only for coordinated repositories; the hub writes no new link.
  The job tells the session to run that pull request's process itself, the step `handed_back` keeps it under the pull request's opaque key, and a repeat gives no second job.
  It holds whoever chose the mode (`tests/platform/hub/coordinator/test_hand_back.py` through the operation and the involvement route, `test_machine.py`).

## Clients

- The web client reads the switch from `GET /v1/config` (`coordinatorDefaultOn`, `web/src/core/work/features.ts`).
- On, the field "Working modes" of the composer starts with `coordinator` ticked while the hub's catalogue offers it (`web/src/ui/composer/Composer.tsx`, `defaultModes`); the person may untick it, and the first change makes the field the person's own.
- What is ticked is what is sent (`Composer.fieldModes`: the person's pick, else the modes of a request kept after a failure that may pass, else the default).
- The agent tool asks the switch at `task create` (`src/agent_platform/coordinatordefault.py`); on, it names `coordinator` with the task unless `--no-coordinator` is given, which asks the hub nothing.
- A failed read of the switch never fails the creation: the task is created with the modes given, and the answer carries `warning` (`code` `coordinator_default_unread`, `read_error` the read's error code), with one line on stderr.
- On the hub's `mode_needs_instruction` for an agent that acts as a session, `tasks.task_create` sends the same request once more without the `coordinator` only the default named (`optional_mode`); a `coordinator` the person named stays refused.
- The task page shows how many pull requests the hub handed back, as one line under the mode's title from the catalogue (`web/src/ui/screens/task/TaskModes.tsx`).
- Every path with the modes and the files it sends; the files of a send are uploaded once per workgroup (web `Attachments.upload`, tool `tasks.task_create`):

| Path | Request | Modes sent | Files uploaded | Test |
| --- | --- | --- | --- | --- |
| W1 first send, catalogue read | new | `coordinator` | once | `modes.test.tsx` path 1 |
| W2 first send before the catalogue | new | none | once | `modes.test.tsx` path 2 |
| W3 retry after a lost answer | the same | `coordinator` | none again | `modes.test.tsx` path 3, `attachments.test.tsx` |
| W4 the same retry, catalogue read late | the same | none | none again | `modes.test.tsx` path 4, `attachments.test.tsx` |
| W5 retry after a change of the person | new | what is ticked | none again | `modes.test.tsx` path 5, `attachments.test.tsx` |
| W6 after a failure that cannot pass | new | the default | none again | `modes.test.tsx` path 6, `attachments.test.tsx` |
| W7 mode unticked | new | none | once | `modes.test.tsx` path 7 |
| W8 switch off or no `coordinator` offered | new | none | once | `modes.test.tsx` path 8 |
| T1 `task create`, switch on | new | the given and `coordinator` | once | `test_coordinator_default.py` |
| T2 T1 refused for a session's agent | the same, sent again | the given | none again | `test_coordinator_default.py` |
| T3 `task create`, the switch not read | new | the given, with a warning | once | `test_coordinator_default.py` |
- Off, or on a hub before the switch (no `features.coordinator_default`), the field starts empty and the tool names only the modes given.
- Tests: `web/tests/ui/modes.test.tsx` (the coordinator as the chosen default), `tests/platform/tool/test_coordinator_default.py`, `tests/platform/hub/modes/test_routes.py` (the refused creation of a session's agent).
