# FLEET-HUB-STARTS – the platform overview names the hub's own restarts

Additive change (ADR-027 section 3).
03-api.md section 4.11, 08-monitoring.md section 3.1.

- `api/platform-fleet.response.json`: the optional `hub_starts` of the answer, null until the hub process recorded its
  start (`agent_hub.health.restarts`): `last_start` the time this process recorded its start, `starts_1h` and
  `starts_24h` the starts of the hub of the last hour and 24 hours with this one, `unclean_24h` those of the 24 hours
  whose process before ended without its orderly stop (a kill for memory among them), and `oom_kill` the processes the
  kernel killed for memory in the hub's container since its cgroup was created (cgroup v2 `memory.events`, null where
  the hub cannot read it).
- The hub counts them from the memory of its process when it makes the answer: no statement and no file, so the
  answer's time does not change (ADR-1191).
- An older hub sends no `hub_starts`; the web client and the agent tool do not show it yet, so nothing else changes.
- Operational data only, for the platform admins who read the overview already: counts and one time, no name and no
  value of a user.
