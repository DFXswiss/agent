-- 20270101120000_merge_constraints_selected_event: the hub selects the settings event of a workgroup as its clients do, by the signed time and then the ID (ADR-1316 D-7, ADR-039)
-- requires: 20261231214800_merge_constraints_state
--
-- The clients and the runner take as a workgroup's settings the newest verified `settings.workgroup` event by its
-- signed header: `ts`, then the event ID, and leave out an event signed more than 120 seconds after the hub received
-- it (`agent_platform.wgsettings.current`, `web/src/core/wg-settings/settings.ts`, ADR-039). The stored state of the
-- kept merge constraints (`hub.wg_merge_constraints_state`) names that same event from now on: `newest_seq` is its
-- `scope_seq`, `newest_ts` and `newest_id` are its signed time and its ID, both NULL while the workgroup has no such
-- event. Every statement of the hub that asks for the newest settings event reads it from this row
-- (`agent_hub.mergepolicy.constraints`), so the constraints the hub keeps are always those of the settings every
-- member reads.
--
-- The two triggers are replaced:
-- - a `settings.workgroup` event becomes the selected one when it is signed in time and later by (`ts`, `id`) than
--   the selected one, whatever order the events arrive in. The state is then what the kept constraints say of exactly
--   that event: `current` or `disputed` when they are its own, `stale` otherwise. A restore that writes the kept
--   constraints before the events ends in the same row as one that writes them after.
-- - kept constraints move the state only when they are those of the selected event, or while no event is selected.
--
-- The existing rows are brought to the same rule below: the selected event by the new order, and for a workgroup
-- where that is another event than before the state its kept constraints have for it. Such a workgroup becomes
-- `stale` until the constraints of the selected event are published, and its admins are told once
-- (`agent_hub.notifications.constraints`). A workgroup whose settings events were all signed out of time has none
-- selected, as for its clients.
--
-- Additive: the previous hub code starts on this schema, ignores the two columns and reads `newest_seq` as before.

ALTER TABLE hub.wg_merge_constraints_state
  ADD COLUMN newest_ts timestamptz,
  ADD COLUMN newest_id uuid,
  ADD CHECK ((newest_ts IS NULL) = (newest_id IS NULL));

CREATE OR REPLACE FUNCTION hub.wg_merge_constraints_state_event() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  worth text := 'stale';
  holds_since timestamptz := NEW.received_at;
BEGIN
  IF NEW.ts > NEW.received_at + interval '120 seconds' THEN
    RETURN NULL;  -- signed out of time: no reader takes it
  END IF;
  SELECT CASE WHEN c.disputed_at IS NULL THEN 'current' ELSE 'disputed' END, coalesce(c.disputed_at, c.published_at)
    INTO worth, holds_since
    FROM hub.wg_merge_constraints c
    WHERE c.wg_id = NEW.scope_id AND c.scope_seq = NEW.scope_seq;
  IF NOT FOUND THEN
    worth := 'stale';
    holds_since := NEW.received_at;
  END IF;
  INSERT INTO hub.wg_merge_constraints_state AS s (wg_id, state, newest_seq, since, held_since, newest_ts, newest_id)
    VALUES (NEW.scope_id, worth, NEW.scope_seq, holds_since, 'epoch', NEW.ts, NEW.id)
    ON CONFLICT (wg_id) DO UPDATE SET state = EXCLUDED.state, newest_seq = EXCLUDED.newest_seq,
      since = EXCLUDED.since, newest_ts = EXCLUDED.newest_ts, newest_id = EXCLUDED.newest_id,
      held_since = CASE WHEN EXCLUDED.state = 'current' THEN s.held_since
        ELSE coalesce(s.held_since, EXCLUDED.since) END
    WHERE s.newest_id IS NULL OR (s.newest_ts, s.newest_id) < (EXCLUDED.newest_ts, EXCLUDED.newest_id);
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION hub.wg_merge_constraints_state_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  worth text := CASE WHEN NEW.disputed_at IS NULL THEN 'current' ELSE 'disputed' END;
BEGIN
  INSERT INTO hub.wg_merge_constraints_state AS s (wg_id, state, newest_seq, since, held_since)
    VALUES (NEW.wg_id, worth, NEW.scope_seq, coalesce(NEW.disputed_at, NEW.published_at), 'epoch')
    ON CONFLICT (wg_id) DO UPDATE SET state = EXCLUDED.state, newest_seq = EXCLUDED.newest_seq, since = EXCLUDED.since,
      held_since = CASE WHEN EXCLUDED.state = 'current' THEN s.held_since
        ELSE coalesce(s.held_since, EXCLUDED.since) END
    -- constraints of another settings event than the selected one leave the workgroup stale, and what is said again
    -- moves no time
    WHERE (s.newest_id IS NULL OR s.newest_seq = EXCLUDED.newest_seq)
      AND (s.newest_seq, s.state) IS DISTINCT FROM (EXCLUDED.newest_seq, EXCLUDED.state);
  RETURN NULL;
END
$$;

-- the selected event of every workgroup with a stored state, by the new order
WITH selected AS (
  SELECT DISTINCT ON (e.scope_id) e.scope_id AS wg_id, e.scope_seq, e.ts, e.id, e.received_at
    FROM hub.event e
    WHERE e.kind = 'settings.workgroup' AND e.scope = 'wg' AND e.ts <= e.received_at + interval '120 seconds'
    ORDER BY e.scope_id, e.ts DESC, e.id DESC
), worth AS (
  SELECT s.wg_id, coalesce(n.scope_seq, 0) AS newest_seq, n.ts, n.id,
      CASE WHEN c.wg_id IS NULL OR c.scope_seq <> coalesce(n.scope_seq, 0) THEN 'stale'
        WHEN c.disputed_at IS NOT NULL THEN 'disputed' ELSE 'current' END AS state,
      CASE WHEN c.wg_id IS NULL OR c.scope_seq <> coalesce(n.scope_seq, 0) THEN coalesce(n.received_at, s.since)
        ELSE coalesce(c.disputed_at, c.published_at) END AS since
    FROM hub.wg_merge_constraints_state s
    LEFT JOIN selected n ON n.wg_id = s.wg_id
    LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = s.wg_id
)
UPDATE hub.wg_merge_constraints_state s
  SET newest_ts = w.ts, newest_id = w.id, newest_seq = w.newest_seq,
    state = CASE WHEN s.newest_seq = w.newest_seq THEN s.state ELSE w.state END,
    since = CASE WHEN s.newest_seq = w.newest_seq THEN s.since ELSE w.since END,
    held_since = CASE WHEN s.newest_seq = w.newest_seq OR w.state = 'current' THEN s.held_since
      ELSE coalesce(s.held_since, w.since) END
  FROM worth w
  WHERE w.wg_id = s.wg_id;
