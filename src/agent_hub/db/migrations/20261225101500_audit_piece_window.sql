-- 20261225101500_audit_piece_window: which pieces of an object the hub accepted, committed with each piece, until one audit row names them all
-- requires: 20261225094600_audit_wait_pieces
--
-- ADR-063 section 1, amendment of 2026-12-25 (ADR-1191): the accepted pieces of one object
-- (`PUT /v1/device/contexts/{object}/chunks/{index}`, `PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}`)
-- are one audit row per window that names every position, instead of one row per position. Until that row is written the
-- positions are here (`agent_hub.audit.pieces`): the transaction that stores a piece adds its position to the open
-- window of its object, so a piece is recorded exactly when it is stored, also when the hub stops right after it, and
-- it takes no global lock. The commit of the object writes the row in its transaction, else the read log's sweeper of
-- any hub process does once the window is over.
-- `positions` is an int4multirange in its text form: every change casts it, so nothing else can be stored in it.
-- `repeated` counts, per position, how often the same piece came again.
-- `opened_at` and `last_at` are the times of the earliest and the latest request, in whatever order they were stored.
-- The hub never deletes a row (E-66), a position never leaves an open window, and a written window never changes.
-- Additive: the previous hub code neither reads nor writes the table; windows open at a rollback stay here, committed,
-- until a hub that knows them writes their rows.

CREATE TABLE hub.audit_piece_window (
  id          bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  route       text        NOT NULL,
  object_id   uuid        NOT NULL,
  actor_id    uuid        NOT NULL,
  actor_kind  text        NOT NULL,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  task_id     uuid,
  session_id  uuid,
  device_id   uuid,
  agent_id    uuid,
  opened_at   timestamptz NOT NULL,
  last_at     timestamptz NOT NULL,
  positions   text        NOT NULL,
  requests    integer     NOT NULL,
  repeated    jsonb       NOT NULL,
  ended_at    timestamptz,
  written_at  timestamptz CHECK (written_at IS NULL OR ended_at IS NOT NULL)
);

-- the one window an accepted piece joins
CREATE UNIQUE INDEX audit_piece_window_open ON hub.audit_piece_window (object_id, route, actor_id, agent_id)
  NULLS NOT DISTINCT WHERE ended_at IS NULL;
-- the windows whose audit row is not written yet: those of one object for its commit, all of them for the sweeper,
-- never the written ones, which only grow
CREATE INDEX audit_piece_window_unwritten ON hub.audit_piece_window (object_id) WHERE written_at IS NULL;

CREATE FUNCTION hub.audit_piece_window_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP <> 'UPDATE' THEN
    RAISE EXCEPTION 'a window of pieces is never removed' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.written_at IS NOT NULL THEN
    RAISE EXCEPTION 'a written window of pieces never changes' USING ERRCODE = 'P0001';
  END IF;
  IF (NEW.id, NEW.route, NEW.object_id, NEW.actor_id, NEW.actor_kind, NEW.org_id, NEW.wg_id, NEW.task_id,
      NEW.session_id, NEW.device_id, NEW.agent_id)
     IS DISTINCT FROM
     (OLD.id, OLD.route, OLD.object_id, OLD.actor_id, OLD.actor_kind, OLD.org_id, OLD.wg_id, OLD.task_id,
      OLD.session_id, OLD.device_id, OLD.agent_id) THEN
    RAISE EXCEPTION 'a window of pieces keeps its object and its actor' USING ERRCODE = 'P0001';
  END IF;
  -- a piece may be stored after one whose request came later, so the time of the first request may still move back
  IF NEW.opened_at > OLD.opened_at OR NEW.last_at < OLD.last_at THEN
    RAISE EXCEPTION 'a window of pieces loses neither its first nor its last request' USING ERRCODE = 'P0001';
  END IF;
  IF NOT NEW.positions::int4multirange @> OLD.positions::int4multirange OR NEW.requests < OLD.requests
     OR (OLD.ended_at IS NOT NULL
         AND (NEW.positions, NEW.requests, NEW.repeated, NEW.ended_at, NEW.opened_at, NEW.last_at)
         IS DISTINCT FROM (OLD.positions, OLD.requests, OLD.repeated, OLD.ended_at, OLD.opened_at, OLD.last_at)) THEN
    RAISE EXCEPTION 'a window of pieces loses no piece, and an ended one takes none' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION hub.audit_piece_window_kept() FROM PUBLIC;
CREATE TRIGGER audit_piece_window_kept BEFORE UPDATE OR DELETE ON hub.audit_piece_window
  FOR EACH ROW EXECUTE FUNCTION hub.audit_piece_window_kept();
CREATE TRIGGER audit_piece_window_no_truncate BEFORE TRUNCATE ON hub.audit_piece_window
  FOR EACH STATEMENT EXECUTE FUNCTION hub.audit_piece_window_kept();
ALTER TABLE hub.audit_piece_window ENABLE ALWAYS TRIGGER audit_piece_window_kept;
ALTER TABLE hub.audit_piece_window ENABLE ALWAYS TRIGGER audit_piece_window_no_truncate;

REVOKE ALL ON hub.audit_piece_window FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.audit_piece_window TO {writer};
