# AGENT-FEATURES-BOUND – the hub keeps up to 88 announced features of a device

Additive contract change (ADR-027 section 3).
No new route, no new field, no new audit action, no new error code, and no feature of its own.

- The hub keeps up to 72 tokens of `Agent-Features` (`agent_hub.device.features.MAX_FEATURES`, before 64).
  Several features come at the same time, each with its own change, and 64 has no room for all of them on a fully configured device.
- `devices[].features` of `api/me-devices.response.json` takes 72 (`maxItems`, before 64).
- The difference of a device's features (`common.json#/$defs/device_feature_difference`) follows: `extra` takes 72 (before 64) and `missing` twice the bound, 144 (before 128).
- The stored fleet answer keeps its form (`agent_hub.platform.fleet_store.FORM` stays 2).
  Every answer stored before fits the wider lists, and an older hub hands a stored answer on without counting them.
- Fixtures: `fixtures/api/me-devices.response/{valid/features-at-bound.json,invalid/features-over-bound.json}`.
- Mixed versions: a hub on a smaller bound refuses no longer announcement; it keeps its first tokens in alphabetical order and cuts the rest.
  What it cuts first is `work.placed`, then `wait.self_pull`, then `vnc`: until that hub is updated it places no work VM from or to the device, sends it every hint and offers no screen of a login there.
  A hub that reads a cut token takes the device for one that has not announced it, so no function starts that the device cannot do.
- Deploy order: the hub first, then the runners.
  A shorter announcement stays whole on every hub, and an older runner with this hub changes nothing.
- The runner version and its minimum stay as they are, and there is no migration.

## 80 since `subscriptions.own` (2026-12-29)

- A fully configured device announces 72 tokens with `subscriptions.own`, so the bound of 72 has no room for a further one.
  The hub keeps up to 80 (`MAX_FEATURES`), and `devices[].features`, `extra` (80) and `missing` (160) follow; the fixtures at and over the bound too.
- A hub of 72 keeps all 72 tokens of today, so hub and runners can be updated in any order.
- The stored fleet answer keeps its form as before.

## 88 since `log.agent_access` (2027-01-02)

- A fully configured device announces 80 tokens with `log.agent_access` (ADR-4880), so the bound of 80 has no room for a further one.
  The hub keeps up to 88 (`MAX_FEATURES`), and `devices[].features`, `extra` (88) and `missing` (176) follow; the fixtures at and over the bound too.
- A hub of 80 keeps all 80 tokens of today, so hub and runners can be updated in any order.
- The stored fleet answer keeps its form as before.

## 81 tokens with `log.agent_chain` (ADR-5003)

- A fully configured device announces 81 tokens with `log.agent_chain`; the bound of 88 keeps them all and leaves room for seven.
- A hub of 80 refuses no connection for the longer list: it keeps the first 80 tokens in sorted order and cuts the last one, `work.placed` (`parse_features` in `src/agent_hub/device/features.py`, read at the connection in `src/agent_hub/stream/routes.py`).
  Until that hub is updated it places no work VM from or to a fully configured central executor.
- Deploy order: the hub of 88 first, then the runners that announce `log.agent_chain`.
- `tests/platform/test_runner_features.py` counts every token the runner's announcing code names and fails before the count reaches the bound.
- With `github.person_act_agent` (ADR-4749) a fully configured device announces 82, and 88 leaves room for six.
  A hub of 80 cuts `wait.self_pull` beside `work.placed` of such a device until it is updated.
