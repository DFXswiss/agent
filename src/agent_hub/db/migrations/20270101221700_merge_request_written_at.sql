-- 20270101221700_merge_request_written_at: when the executor last let a write of a merge request go out (ADR-1660 section 4)
-- requires: 20261231040500_base_take
--
-- `written_at`: stamped by the executor right before every send of the request's merge write, also of an enqueue, and
-- committed before it (`agent_hub.merging.executor._proof`). A head the hub's row names counts as later than the
-- pinned one only where GitHub's time of it is later than the request's creation and than this write: one pushed and
-- taken back before the write does not say that the write merged nothing (note 21 of section 4). Null for a request no
-- write went out for and for one written before this migration; both count from their creation, as before.
--
-- Additive: the previous hub code neither reads nor writes the column. No index: read by the primary key alone.

ALTER TABLE hub.merge_request ADD COLUMN written_at timestamptz;
