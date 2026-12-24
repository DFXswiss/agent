-- 20261224090005_core_pull_intent_start: a partial index of the pending starts of the light checks the hub carries out while the records decide
-- requires: 20261221230823_core_pull_intent_hub
--
-- While the switch `records_decide` is on, the planner marks the start of the light checks of a head and its one
-- recovery (`ci_dispatch`, `ci_recover`) with the detail `records` = `true` and records them in the mode `live`
-- (`agent_hub.prflow.plan`, `agent_hub.prflow.store.record_new`); the job `prflow.dispatch` (`agent_hub.prflow.dispatch`)
-- carries them out once each through the coordinator role of the shared provider, recording its run in
-- `hub.core_pull_intent_run` as `prflow.live` does. No other intent carries that mark. No row changes, and the table
-- stays append-only.
--
-- The job reads the pending marked intents in pages with a cursor of `recorded_at` and `id` (ADR-1191 section 6: one
-- index-backed statement, at most `LIMIT` rows past the cursor), as `prflow.ready` reads its own on
-- `core_pull_intent_hub`. It includes `org_id` and `key`, so the page is found on the index alone and an intent that
-- already ran is never fetched from the table.
CREATE INDEX core_pull_intent_start ON hub.core_pull_intent (recorded_at, id) INCLUDE (org_id, key)
  WHERE (detail ->> 'records') = 'true';
