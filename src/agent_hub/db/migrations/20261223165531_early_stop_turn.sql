-- 20261223165531_early_stop_turn: The runner's turn of the turn end an early-stop case reports, carried back with its continuation (#2310)
-- requires: 20261223084500_early_stop_event
--
-- Review 2 of #2194, findings 1 and 3: a case named its turn end only by the device time of its `idle` transition, and
-- the continuation carried no identity of that turn back to the device, so the device compared two of its own reads
-- around the hand-over instead of the turn the case answers.
--
-- `turn` of a `found` row: the number of the turn the runner's store counted for the session when that turn ended
-- (`runner.session_turn`, `agent_runner.sessions.records`), as the report `session.stopped_early {rule, cause, at, turn}`
-- names it. The hub lists it with the continuation (`agent_hub.notices.early_stop`), and the device hands the
-- continuation only while, under the session's delivery lock, its own count is still that number. NULL for a report
-- of a runner before #2310, which names none; every row before this migration has none. Only a `found` row carries one.
--
-- Rollout. Additive only: one nullable column without a default (no rewrite of the append-only table, whose triggers
-- refuse only updates and deletes of rows), no index. The hub before this change neither reads nor writes it.

ALTER TABLE hub.early_stop_event
  ADD COLUMN turn bigint NULL CHECK (turn >= 1),
  ADD CONSTRAINT early_stop_event_turn_found CHECK (turn IS NULL OR event = 'found');
