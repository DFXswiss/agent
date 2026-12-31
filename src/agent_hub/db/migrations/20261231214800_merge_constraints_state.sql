-- 20261231214800_merge_constraints_state: what the hub's merge constraints of a workgroup are worth now, stored with every change that moves it (KONZEPT E-101, ADR-1316 D-7)
-- requires: 20261219132049_wg_merge_constraints
-- requires: 20261218170000_merge_requests
--
-- `GET /v1/workgroups/{{wg}}/merge-constraints`, the tree of the merge conditions and every merge that waits name one
-- word for what the hub keeps of a workgroup's newest settings event. Before, each read worked it out from `hub.event`
-- and `hub.wg_merge_constraints`; KONZEPT E-101 asks that a value a page shows lies stored. `wg_merge_constraints_state`
-- is that value, one row per workgroup with a settings event or a publication; a workgroup without a row is
-- `unpublished`.
--
-- - `state`: `current` (the kept constraints mirror the newest settings event), `disputed` (they do, and two
--   publications of it differ) or `stale` (the newest settings event has none).
-- - `newest_seq`: the `scope_seq` of the newest settings event, 0 without one.
-- - `since`: since when the state holds for that event. A newer settings event of a stale workgroup starts it again:
--   its own publication is still on its way.
-- - `told_seq`: the settings event of which the organization's admins were told
--   (`agent_hub.notifications.constraints`), so they are told once per event, whichever process tells them.
-- - `held_since`: since when merges may have been refused because the constraints were not current, NULL when none is
--   to be taken up again. It is set when the constraints stop being current and stays, over further settings events and
--   disputes, until the merges refused since then were taken up again after a publication
--   (`agent_hub.merging.resume`), which moves it on as it works through them. `epoch` for a workgroup whose
--   constraints were never current.
--
-- Two triggers write the row in the transaction of the change itself, for every writer, also the previous hub code
-- during a deploy and a restore: the insert of a `settings.workgroup` event, and the insert or update of the kept
-- constraints (a publication or a dispute). An event older than the newest one known changes nothing. The writer sets
-- `told_seq` and `held_since` only.
--
-- The rows of the existing workgroups are filled below, after the triggers exist, from the same two tables, by
-- the index `event_wg_settings` where the database holds rows (its migration `20261219132050` runs outside a
-- transaction, so none inside one may require it; a new database has no workgroup to fill). Nobody was
-- told yet of a workgroup that is stale then, so its admins are told once after the deploy.
--
-- `merge_request.resumed_at`: when a refused merge request was last taken up again; its wait for the hub's facts counts
-- from there (`agent_hub.merging.executor._facts_limit`).
-- Additive: the previous hub code starts on this schema and ignores the table and the column.

CREATE TABLE hub.wg_merge_constraints_state (
  wg_id       uuid        PRIMARY KEY,
  state       text        NOT NULL CHECK (state IN ('current', 'stale', 'disputed')),
  newest_seq  bigint      NOT NULL CHECK (newest_seq >= 0),
  since       timestamptz NOT NULL,
  told_seq    bigint,
  held_since  timestamptz,
  CHECK (state = 'current' OR held_since IS NOT NULL)
);

CREATE INDEX wg_merge_constraints_state_untold ON hub.wg_merge_constraints_state (since)
  WHERE state <> 'current' AND told_seq IS DISTINCT FROM newest_seq;
CREATE INDEX wg_merge_constraints_state_held ON hub.wg_merge_constraints_state (since)
  WHERE state = 'current' AND held_since IS NOT NULL;

REVOKE ALL ON hub.wg_merge_constraints_state FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.wg_merge_constraints_state TO {writer};

CREATE FUNCTION hub.wg_merge_constraints_state_event() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO hub.wg_merge_constraints_state AS s (wg_id, state, newest_seq, since, held_since)
    VALUES (NEW.scope_id, 'stale', NEW.scope_seq, NEW.received_at, 'epoch')
    ON CONFLICT (wg_id) DO UPDATE SET state = 'stale', newest_seq = EXCLUDED.newest_seq, since = EXCLUDED.since,
      held_since = coalesce(s.held_since, EXCLUDED.since)
    WHERE s.newest_seq < EXCLUDED.newest_seq;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.wg_merge_constraints_state_event() FROM PUBLIC;

CREATE FUNCTION hub.wg_merge_constraints_state_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  worth text := CASE WHEN NEW.disputed_at IS NULL THEN 'current' ELSE 'disputed' END;
BEGIN
  INSERT INTO hub.wg_merge_constraints_state AS s (wg_id, state, newest_seq, since, held_since)
    VALUES (NEW.wg_id, worth, NEW.scope_seq, coalesce(NEW.disputed_at, NEW.published_at), 'epoch')
    ON CONFLICT (wg_id) DO UPDATE SET state = EXCLUDED.state, newest_seq = EXCLUDED.newest_seq, since = EXCLUDED.since,
      held_since = CASE WHEN EXCLUDED.state = 'current' THEN s.held_since
        ELSE coalesce(s.held_since, EXCLUDED.since) END
    -- constraints of an older settings event than the newest one leave the workgroup stale, and what is said again
    -- moves no time
    WHERE s.newest_seq <= EXCLUDED.newest_seq
      AND (s.newest_seq, s.state) IS DISTINCT FROM (EXCLUDED.newest_seq, EXCLUDED.state);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.wg_merge_constraints_state_kept() FROM PUBLIC;

CREATE TRIGGER event_merge_constraints_state AFTER INSERT ON hub.event
  FOR EACH ROW WHEN (NEW.kind = 'settings.workgroup' AND NEW.scope = 'wg')
  EXECUTE FUNCTION hub.wg_merge_constraints_state_event();
CREATE TRIGGER wg_merge_constraints_state AFTER INSERT OR UPDATE ON hub.wg_merge_constraints
  FOR EACH ROW EXECUTE FUNCTION hub.wg_merge_constraints_state_kept();

INSERT INTO hub.wg_merge_constraints_state (wg_id, state, newest_seq, since, held_since)
SELECT found.wg_id, found.state, found.newest_seq,
    CASE found.state WHEN 'stale' THEN coalesce(found.received_at, found.published_at) WHEN 'disputed' THEN found.disputed_at
      ELSE found.published_at END,
    CASE found.state WHEN 'current' THEN NULL WHEN 'disputed' THEN found.disputed_at
      ELSE coalesce((SELECT min(e.received_at) FROM hub.event e WHERE e.scope_id = found.wg_id
        AND e.kind = 'settings.workgroup' AND e.scope_seq > found.kept_seq), 'epoch') END
  FROM (
    SELECT w.id AS wg_id, coalesce(n.scope_seq, 0) AS newest_seq, n.received_at, c.scope_seq AS kept_seq,
        c.published_at, c.disputed_at,
        CASE WHEN c.scope_seq IS DISTINCT FROM coalesce(n.scope_seq, 0) THEN 'stale'
          WHEN c.disputed_at IS NOT NULL THEN 'disputed' ELSE 'current' END AS state
      FROM hub.wg w
      LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = w.id
      LEFT JOIN LATERAL (SELECT e.scope_seq, e.received_at FROM hub.event e WHERE e.scope_id = w.id
        AND e.kind = 'settings.workgroup' ORDER BY e.scope_seq DESC LIMIT 1) n ON true
      WHERE c.wg_id IS NOT NULL OR n.scope_seq IS NOT NULL
  ) found
  ON CONFLICT (wg_id) DO NOTHING;

ALTER TABLE hub.merge_request ADD COLUMN resumed_at timestamptz NULL;
