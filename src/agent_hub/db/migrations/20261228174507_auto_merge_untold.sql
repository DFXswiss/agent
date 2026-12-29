-- 20261228174507_auto_merge_untold: auto-merge keeps the outcome notice of the hub's own decision until the next device report hands it to the task (ADR-695 section 10 point 9)
-- requires: 20261226091500_auto_merge_not_admin
--
-- Since the amendment of 2026-12-28 the hub takes the outcome of an ended attempt in its own pass and orders the next
-- one at once (`agent_hub.automerge.hubdecide`). The notice of such an outcome (`merged`, `refused`, `stopped`) reaches
-- the session only through a device report (`tell` of `POST /v1/device/pr-watch`), and the row no longer names the
-- ended attempt once the next one is ordered. `untold` keeps that notice (event, reason, code, head key and head) until
-- the next report of the link hands it over and clears it (`agent_hub.automerge.store.decide`), so it reaches the
-- session exactly once; the report reads it with the state and needs no statement of its own (ADR-1191).
-- Null for every row before; additive: the previous hub code starts on this schema and ignores it.

ALTER TABLE hub.auto_merge_state ADD COLUMN untold jsonb;
