# COORDINATOR-DEFAULT – the working mode coordinator as the chosen default of a new task

The owner's order of 2026-12-21, verbatim: "Turn the mode on for every task by default".
The decision is recorded in [ADR-1417](../../docs/platform/adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "The chosen default", and in [ADR-098](../../docs/platform/adr/098-working-modes.md) section 3.

Additive contract change (ADR-027 section 3) behind the feature switch `coordinator_default` (`src/agent_hub/features.json`, ADR-906 section 11).
While the switch is off the web client and the agent tool behave exactly as before.

## API

- `GET /v1/config`: `features.coordinator_default` (`api/config.response.json`).
- No route, request or answer changes: a mode chosen with a new task is the existing `modes` of `POST /v1/tasks`, switched on as the person's choice with the ways `web` and `tool` (ADR-098 section 3).

## Hub

- The hub only publishes the switch; it chooses no mode for anybody (ADR-098 section 2, KONZEPT E-32).

## Clients

- The web client reads the switch from `GET /v1/config` (`coordinatorDefaultOn`, `web/src/core/work/features.ts`).
- On, the field "Working modes" of the composer starts with `coordinator` ticked while the hub's catalogue offers it (`web/src/ui/composer/Composer.tsx`, `defaultModes`); the person may untick it, and the first change makes the field the person's own.
- The agent tool asks the switch at `task create` (`src/agent_platform/coordinatordefault.py`); on, it names `coordinator` with the task unless `--no-coordinator` is given, which asks the hub nothing.
- Off, or on a hub before the switch (no `features.coordinator_default`), the field starts empty and the tool names only the modes given.
- Tests: `web/tests/ui/modes.test.tsx` (the coordinator as the chosen default), `tests/platform/tool/test_coordinator_default.py`.
