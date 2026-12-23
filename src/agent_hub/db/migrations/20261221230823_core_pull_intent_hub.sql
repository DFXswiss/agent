-- 20261221230823_core_pull_intent_hub: widens the mode CHECK of hub.core_pull_intent to the hub's own Ready writes (WP-29b of ADR-1932)
-- requires: 20261218193540_core_pull_intent_run
--
-- A runner decides nothing about Ready and writes no Ready any more (the owner's rule of 2026-12-21, ADR-1932). The hub
-- records a `ready` intent of the mode `hub` when it decided Ready from its own facts - for a session's
-- `github.update_pull_request` with `draft` false (`agent_hub.operations.readying`) and for auto-merge's Ready of a
-- finished draft (`agent_hub.automerge.store`) - and its job `prflow.ready` (`agent_hub.prflow.ready`) carries it out
-- once with the organization's `pull.lifecycle` writer of the coordinator role (`prflow.live.OrgWriters`, never the
-- merge executor's `merge` token), recording its run in `hub.core_pull_intent_run` as `prflow.live` does; a
-- `draft_hold` intent of the mode `hub` sets a newer head that a push made ready back to draft. The CHECK of `mode`
-- keeps `shadow` and `live` and adds `hub`; no row changes, and the table stays append-only.

ALTER TABLE hub.core_pull_intent DROP CONSTRAINT core_pull_intent_mode_check;
ALTER TABLE hub.core_pull_intent ADD CONSTRAINT core_pull_intent_mode_check CHECK (mode IN ('shadow', 'live', 'hub'));

-- The job `prflow.ready` reads the pending `hub` intents (its Ready and its compensation back to draft) in pages with
-- a cursor of `recorded_at` and `id` (ADR-1191 section 6: one index-backed statement, at most `LIMIT` rows past the
-- cursor). It includes `kind`, `org_id` and `key`, so its read of stuck claims (`prflow.ready.STUCK`) reads the window
-- from the index alone and fetches only the stuck rows.
CREATE INDEX core_pull_intent_hub ON hub.core_pull_intent (recorded_at, id) INCLUDE (kind, org_id, key)
  WHERE mode = 'hub';
