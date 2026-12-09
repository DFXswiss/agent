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
-- The `release_*` columns are the hub's working state of the newest request only: the next request of the session
-- replaces them. So that nothing the hub received is lost (KONZEPT E-66, the hub does not delete), every request,
-- answer, cut and clearing of the mark is also kept for good in `session_release` [AO] (`agent_hub.sessions.prompts.
-- release_history`): one row per change with the mark as it is after the change - `requested` (the request: its time,
-- target, cut, prompt and need), `answered` (the device's `session_release`: `outcome`), `cut` (the device's cut and
-- its prompt, from the answer `cutting` or the session's `stopping`/`stopped` with `device_short`) and `closed` (the
-- mark cleared: `busy`, no answer in time, or the end of the session). Like `session_transition` it has no foreign key,
-- and the writer may only add rows. The foreign keys of the new columns restrict the delete of the device or session
-- they name (the hub deletes neither); none sets a value to NULL.
--
-- Additive: the previous hub code starts on this schema and never reads the columns or the table.

ALTER TABLE hub.session
  ADD COLUMN release_requested_at timestamptz NULL,
  ADD COLUMN release_closed_at timestamptz NULL,
  ADD COLUMN release_target uuid NULL REFERENCES hub.device (id) ON DELETE RESTRICT,
  ADD COLUMN release_cut boolean NULL,
  ADD COLUMN release_event_id uuid NULL,
  ADD COLUMN release_outcome text NULL CHECK (release_outcome IN ('releasing', 'cutting', 'busy')),
  ADD COLUMN release_need_mib integer NULL CHECK (release_need_mib >= 0),
  ADD COLUMN moved_from uuid NULL REFERENCES hub.session (id) ON DELETE RESTRICT;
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

CREATE TABLE hub.session_release (
  session_id   uuid        NOT NULL,
  seq          integer     NOT NULL CHECK (seq >= 1),
  kind         text        NOT NULL CHECK (kind IN ('requested', 'answered', 'cut', 'closed')),
  at           timestamptz NOT NULL,
  requested_at timestamptz NOT NULL,
  target       uuid        NULL,
  cut          boolean     NOT NULL,
  event_id     uuid        NULL,
  need_mib     integer     NOT NULL CHECK (need_mib >= 0),
  outcome      text        NULL CHECK (outcome IN ('releasing', 'cutting', 'busy')),
  closed_at    timestamptz NULL,
  PRIMARY KEY (session_id, seq),
  CHECK (cut = (event_id IS NOT NULL))
);
CREATE TRIGGER session_release_no_change BEFORE UPDATE OR DELETE ON hub.session_release
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER session_release_no_truncate BEFORE TRUNCATE ON hub.session_release
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.session_release ENABLE ALWAYS TRIGGER session_release_no_change;
ALTER TABLE hub.session_release ENABLE ALWAYS TRIGGER session_release_no_truncate;
REVOKE ALL ON hub.session_release FROM PUBLIC;
GRANT SELECT, INSERT ON hub.session_release TO {writer};
