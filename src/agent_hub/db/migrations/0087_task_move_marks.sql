-- The marks of a task that moves off a device short of room (ADR-631 sections 3, 4 and 6; implementation step 3).
--
-- On the main session the hub asks to release (`agent_hub.capacity.marks`):
-- - `release_requested_at`: the hub time of the request (the mark `release_requested`; not a state, the session keeps
--   its state); `release_closed_at`: the time the mark was cleared again (`busy`, no answer within the timeout, or the
--   end of the session). The mark is open while the first is set and the second is not.
-- - `release_target`: the device with room the hub chose (the stored target of section 3 step 4).
-- - `release_cut`: the request asks to cut a turn that waits for a work VM (section 6); `release_event_id`: the
--   queue prompt that started that turn, delivered again to the next main session (with a cut and only then).
-- - `release_outcome`: the device's answer (`session_release`): `releasing`, `cutting` or `busy`.
-- - `release_need_mib`: the RAM the task needed at the request (its work VMs and its starts waiting in a VM start
--   queue, `agent_hub.capacity.room.need_mib`); booked on the target while the mark is open and for the next session
--   until it has a VM, also after the device withdrew the waiting start at a cut (section 6 step 3).
-- On the next main session a move created (`agent_hub.sessions.prompts.carry_over`): `moved_from`, the released session
-- (at most one next session per release); after a cut also the existing `failover_of` = the cut session.
-- On the task: `moved_at`, the time of its newest move to another device (the cooldown of the job `capacity.rebalance`;
-- a request answered `busy` or not answered starts none), and `move_after_turn`, set while a turn that could not be cut
-- runs (section 6 step 5).
--
-- Additive: the previous hub code starts on this schema and never reads the columns.

ALTER TABLE hub.session
  ADD COLUMN release_requested_at timestamptz NULL,
  ADD COLUMN release_closed_at timestamptz NULL,
  ADD COLUMN release_target uuid NULL REFERENCES hub.device (id) ON DELETE SET NULL,
  ADD COLUMN release_cut boolean NULL,
  ADD COLUMN release_event_id uuid NULL,
  ADD COLUMN release_outcome text NULL CHECK (release_outcome IN ('releasing', 'cutting', 'busy')),
  ADD COLUMN release_need_mib integer NULL CHECK (release_need_mib >= 0),
  ADD COLUMN moved_from uuid NULL REFERENCES hub.session (id) ON DELETE SET NULL;
ALTER TABLE hub.session ADD CONSTRAINT session_release_mark CHECK (
  (release_requested_at IS NULL AND release_closed_at IS NULL AND release_cut IS NULL
    AND release_event_id IS NULL AND release_outcome IS NULL AND release_need_mib IS NULL)
  OR (release_requested_at IS NOT NULL AND release_cut IS NOT NULL AND release_need_mib IS NOT NULL
    AND release_cut = (release_event_id IS NOT NULL)));
CREATE UNIQUE INDEX session_moved_from ON hub.session (moved_from) WHERE moved_from IS NOT NULL;
CREATE INDEX session_release_open ON hub.session (release_target)
  WHERE release_requested_at IS NOT NULL AND release_closed_at IS NULL;

ALTER TABLE hub.task
  ADD COLUMN moved_at timestamptz NULL,
  ADD COLUMN move_after_turn timestamptz NULL;
