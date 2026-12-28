# COORDINATOR-DEFAULT – the working mode coordinator as the chosen default of a new task

Whether a new task starts with the working mode `coordinator` preselected is a setting of the organization, empty by default.
The decision is recorded in [ADR-1417](../../docs/platform/adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addenda "The chosen default" and "The default is a setting", in [ADR-098](../../docs/platform/adr/098-working-modes.md) sections 2 and 3, and in the addenda of 2026-12-21 and 2026-12-27 to [KONZEPT E-32](../../docs/platform/KONZEPT.md#e-32).

The contract change is additive (ADR-027 section 3) but for the feature switch `coordinator_default`, which is removed with its last reader.
The setting belongs to task handling and is there while the switch `task_handling` is on ([ADR-1012.md](ADR-1012.md)).

## API

- `GET /v1/orgs/{org}/task-handling`: `default_modes` in `settings` and `defaults` (`common.json#/$defs/task_handling_settings`), a list that is empty or names `coordinator`; optional, because an older hub does not answer it.
- `PUT /v1/orgs/{org}/task-handling`: the optional `default_modes` (`api/org-task-handling-put.request.json`); without it the stored value stays, never `null`, an unknown mode is `400 request_invalid`.
- `audit/org.task_handling.json`: `default_modes` as the flat value `coordinator` or `none`, where it changed.
- `GET /v1/config`: `features.coordinator_default` is removed (`api/config.response.json`); a client of before reads an absent switch as off.
- A mode chosen with a new task is the existing `modes` of `POST /v1/tasks`, switched on as the person's choice with the ways `web` and `tool` (ADR-098 section 3).

## Hub

- The hub keeps and answers the setting (`agent_hub.handling.settings`, hub migrations `20261227204500_org_default_modes` and `20261228012000_org_default_modes_flat`); it chooses no mode for anybody (ADR-098 section 2).
- It refuses a mode named by an agent that acts as a platform session (`mode_needs_instruction`, `agent_hub.modes.choice.person_choice`): the refused creation leaves no task (`tests/platform/hub/modes/test_routes.py`).

## Clients

- The web client reads the setting with the preselected handling, in one request (`useHandling`, `web/src/ui/composer/HandlingChoice.tsx`).
- Where it names `coordinator`, the field "Working modes" of the composer starts with it ticked while the hub's catalogue offers it (`web/src/ui/composer/Composer.tsx`, `defaultModes`); the person may untick it, and the first change makes the field the person's own.
- What is ticked is what is sent (`Composer.fieldModes`: the person's pick, else the modes of a request kept after a failure that may pass, else the default).
- An admin sets it on the page "Task handling" or with `org task-handling --set default_modes=coordinator`; `none` empties it.
- The agent tool reads the setting at `task create` (`src/agent_platform/coordinatordefault.py`) and names `coordinator` with the task where the setting has it, unless `--no-coordinator` is given, which asks the hub nothing.
- A failed read of the setting never fails the creation: the task is created with the modes given, and the answer carries `warning` (`code` `default_modes_unread`, `read_error` the read's error code), with one line on stderr.
- A hub that does not serve the setting (older, or with task handling off) names none, and that is no failed read.
- On the hub's `mode_needs_instruction` for an agent that acts as a session, `tasks.task_create` sends the same request once more without the `coordinator` only the default named (`optional_mode`); a `coordinator` the person named stays refused.
- Every path with the modes and the files it sends; the files of a send are uploaded once per workgroup (web `Attachments.upload`, tool `tasks.task_create`):

| Path | Request | Modes sent | Files uploaded | Test |
| --- | --- | --- | --- | --- |
| W1 first send, setting and catalogue read | new | `coordinator` | once | `modes.test.tsx` path 1 |
| W2 first send before the catalogue | new | none | once | `modes.test.tsx` path 2 |
| W3 retry after a lost answer | the same | `coordinator` | none again | `modes.test.tsx` path 3, `attachments.test.tsx` |
| W4 the same retry, catalogue read late | the same | none | none again | `modes.test.tsx` path 4, `attachments.test.tsx` |
| W5 retry after a change of the person | new | what is ticked | none again | `modes.test.tsx` path 5, `attachments.test.tsx` |
| W6 after a failure that cannot pass | new | the default | none again | `modes.test.tsx` path 6, `attachments.test.tsx` |
| W7 mode unticked | new | none | once | `modes.test.tsx` path 7 |
| W8 setting empty or no `coordinator` offered | new | none | once | `modes.test.tsx` path 8 |
| W9 the setting not read | new | none, said in the form | once | `modes.test.tsx` path 9 |
| T1 `task create`, the setting names it | new | the given and `coordinator` | once | `test_coordinator_default.py` |
| T2 T1 refused for a session's agent | the same, sent again | the given | none again | `test_coordinator_default.py` |
| T3 `task create`, the setting not read | new | the given, with a warning | once | `test_coordinator_default.py` |
| T4 `task create`, setting empty | new | the given | once | `test_coordinator_default.py` |

## Fixtures

- `api/config.response/invalid/features-coordinator-default-removed.json`: the removed switch is refused.
- `api/org-task-handling.response/valid/default-modes.json`, `invalid/default-modes-not-a-list.json`.
- `api/org-task-handling-put.request/valid/default-modes.json`, `invalid/default-mode-unknown.json`.
- `audit/org.task_handling/valid/default-modes.json`, `invalid/default-modes-list.json`.
