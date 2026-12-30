# RUN-USAGE-RECORD – contract changes (the use of a placed test run counts for its subscription)

ADR-027 section 3 (additive), [ADR-2970](../../docs/platform/adr/2970-a-test-run-gets-model-access-through-a-grant-of-its-own.md).

- `outbox/objects.json`, `body_run_usage`: the optional `subscription_id`, the subscription record that served the requests.
  The hub adds them to the use of that subscription by the rule of `usage`: only a record that may serve the run's session counts, any other one is dropped without an error.
  Without the field - a run on the platform key, an older runner - the use counts for the session alone, as before.
- `api/device-state.response.json`: `subscriptions.run_usage_records`, the constant true, sent by every hub of the change; absent from an older hub, and the runner then leaves the field out.
- A hub from before the change refuses an item with the field, for example after a way back of the hub.
  The runner then sends it once more, as a new item and without it.
- The runner version rises by the raise file `runner_raises/PR-4450.json` of both packages (kind `rule`); the minimum runner version stays.
- Fixtures: `fixtures/outbox/run_usage/valid/subscription.json`, `invalid/subscription-null.json`,
  `fixtures/api/device-state.response/valid/subscriptions-run-usage-records.json`, `invalid/subscriptions-run-usage-records-false.json`.
