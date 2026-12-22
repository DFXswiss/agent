# COORDINATOR-DEFAULT – the working mode coordinator as the chosen default of a new task

The owner's order of 2026-12-21, verbatim: "Turn the mode on for every task by default".
The decision is recorded in [ADR-1417](../../docs/platform/adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "The chosen default", in [ADR-098](../../docs/platform/adr/098-working-modes.md) sections 2 and 3, and in the addendum of 2026-12-21 to [KONZEPT E-32](../../docs/platform/KONZEPT.md#e-32), which it amends for this one mode.

Additive contract change (ADR-027 section 3) behind the feature switch `coordinator_default` (`src/agent_hub/features.json`, ADR-906 section 11).
While the switch is off the web client and the agent tool behave exactly as before.

## API

- `GET /v1/config`: `features.coordinator_default` (`api/config.response.json`).
- No route, request or answer changes: a mode chosen with a new task is the existing `modes` of `POST /v1/tasks`, switched on as the person's choice with the ways `web` and `tool` (ADR-098 section 3).

## Hub

- The hub only publishes the switch; it chooses no mode for anybody (ADR-098 section 2).
- It refuses a mode named by an agent that acts as a platform session, as before (`mode_needs_instruction`, `agent_hub.modes.choice.person_choice`): the refused creation leaves no task (`tests/platform/hub/modes/test_routes.py`).

## Clients

- The web client reads the switch from `GET /v1/config` (`coordinatorDefaultOn`, `web/src/core/work/features.ts`).
- On, the field "Working modes" of the composer starts with `coordinator` ticked while the hub's catalogue offers it (`web/src/ui/composer/Composer.tsx`, `defaultModes`); the person may untick it, and the first change makes the field the person's own.
- What is ticked is what is sent (`Composer.fieldModes`: the person's pick, else the modes of a request kept after a failure that may pass, else the default); every path of the composer with the modes it sends, each a test of `web/tests/ui/modes.test.tsx`:
  1. First send with the catalogue read: `coordinator` ticked and sent.
  2. First send before the catalogue was read: no field, no `modes`.
  3. Retry after a lost answer (a failure that may pass), field untouched: the same request (its `task_id`), `coordinator` still ticked and sent.
  4. The same retry when the first send went before the catalogue was read: the field shows the kept request's modes (none), not the default, and the same request without `modes` is repeated - never a second task.
  5. Retry after the person changed the field: a new request with what is ticked.
  6. After a failure that cannot pass: the request is dropped, the field shows the default again, and a new request sends it.
  7. Mode unticked: no `modes`, and the pick stays the person's.
  8. Switch off, or no `coordinator` in the catalogue: nothing ticked, no `modes`.
- The agent tool asks the switch at `task create` (`src/agent_platform/coordinatordefault.py`); on, it names `coordinator` with the task unless `--no-coordinator` is given, which asks the hub nothing.
- The default never makes a `task create` fail that succeeds without it (`coordinatordefault.create`): on the hub's `mode_needs_instruction` for an agent that acts as a session, the tool creates the task once more without the `coordinator` only the default named; a `coordinator` the person named stays refused.
- Off, or on a hub before the switch (no `features.coordinator_default`), the field starts empty and the tool names only the modes given.
- Tests: `web/tests/ui/modes.test.tsx` (the coordinator as the chosen default), `tests/platform/tool/test_coordinator_default.py`, `tests/platform/hub/modes/test_routes.py` (the refused creation of a session's agent).
