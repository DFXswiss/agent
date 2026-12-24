# E-92-V5-WAITING-POSITIVE – the waiting bounds of get_context have no 0

Narrowing of an optional field no sender ever filled with 0 (ADR-027 section 3), a follow-up of `E-92-V5.md` (#2046, its second review).

- `mcp/objects.json`, `get_context.limits`: `subagent_max_task_live` and `subagent_max_device_waiting` take the form `positive` of `common.json` (1 and above) instead of `count` (0 and above), as their description already said.
- The hub publishes both settings from 1 to 1000 (`agent_hub.config._bounded_int`), and the runner leaves out a 0 it reads (`agent_runner.subagents.limits.of`), so no guest ever got a 0 there.
- The guest contract change is `E-92-V5-WAITING-POSITIVE`; it needs no gate of its own, because the runner sends both fields only to a guest with `E-92-V5-WAITING-LIMITS` and never with 0.
