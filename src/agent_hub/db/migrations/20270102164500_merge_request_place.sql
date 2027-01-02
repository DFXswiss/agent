-- 20270102164500_merge_request_place: the place in line of a merge request that waits behind another pull request (ADR-1660 section 4)
-- requires: 20261231040500_base_take
--
-- `place_since`: when the request first waited behind another pull request that changes one of its files
-- (`base_place`, `agent_hub.merging.basetake`); it orders the line of these requests and is never set again, so the
-- request keeps its place whatever it waits for in between. `place_until`: when that wait is over at the latest and the
-- request takes its turn beside whoever holds the place. Both are null for a request that never waited so, and for one
-- that waited so before this migration: the executor claims such a one once more and sets them then.
--
-- `waits_for` names, while the request waits so, the row of `hub.base_take` that holds the place or the request that is
-- ahead in line.
--
-- Additive: the previous hub code neither reads nor writes the columns. No index: read by the primary key, or among the
-- queued requests of one base.

ALTER TABLE hub.merge_request ADD COLUMN place_since timestamptz;
ALTER TABLE hub.merge_request ADD COLUMN place_until timestamptz;
