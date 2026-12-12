"""The model-access records of the families `openai` and `google` at the central executor (ADR-1027; ADR-538
sections 1 to 4, rule E-62, owner decision 1 of 2026-12-12).

Runs only in a central executor (`CENTRAL_EXECUTOR=on`, ADR-538 step P2): every entry point refuses on any other
device before it reads anything (`records.central`). A runner device never opens, checks, stores or provisions such a
record - it holds no key that opens one, the hub never hands it one (`agent_hub.model_credentials`) and never sends it
`model.check` or `model.login`.

- `records` - fetch and open a record with the executor's device key, seal a login's result to the central executors;
- `checks` - the check of a record (`model.check`): the provider lists its models with the key;
- `handlers` - the device requests `model.check` and `model.login` (`HANDLERS`, registered by the central executor's
  request service of step P2, never discovered by a runner device's).
"""
