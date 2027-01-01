-- 20270101124100_merge_constraints_dispute_told: a dispute of a settings event whose admins were already told that it is stale is told as well, and the place of the refused merges taken up again names a request (ADR-1316 D-7)
-- requires: 20261231123425_merge_constraints_notice
-- requires: 20270101120000_merge_constraints_selected_event
--
-- `told_seq` of `hub.wg_merge_constraints_state` named the settings event the admins were told of, whatever the cause,
-- so a dispute after a stale notice of the same event told nobody, though it needs another repair. From now on it names
-- the settings event whose present state they were told of: the trigger that stores a publication or a dispute clears it
-- with every change of the state, in the same transaction. While one settings event is selected, its state moves only
-- from `stale` to `current` to `disputed`, and what is said again changes nothing, so no cause is told twice. The
-- condition and the partial index `wg_merge_constraints_state_untold` stay as they are.
--
-- `held_id` is the ID of the last refused request a pass of `agent_hub.merging.resume` looked at, beside its end in
-- `held_since`: the next page starts strictly behind that pair, so requests that ended at the same instant are all read,
-- each once. It is NULL where no request was looked at yet; the page then starts at the time itself. The index
-- `merge_request_held` has the order (`wg_id`, `ended_at`, `id`) already.
--
-- Both functions are those of 20270101120000_merge_constraints_selected_event, equal but for these two columns:
-- - the one of the kept constraints clears `told_seq`. The one of the settings events does not: an event is inserted once
--   and never selected again after a later one, so `told_seq` can hold its number before it arrives only when a restore
--   wrote its disputed constraints first and the admins were told of that dispute. Clearing it there would tell them
--   twice.
-- - both keep `held_id` with the `held_since` they keep, and clear it where they set `held_since` anew.
--
-- The workgroups whose admins were told of the selected event by now, but not of its present state, are told of that
-- state once after the deploy; the notifications (index `notification_kind_ref`) say which.
--
-- Additive: the previous hub code starts on this schema, and its own condition then tells of a dispute too. It moves and
-- clears `held_since` without naming `held_id`, so no CHECK ties the two together; an ID it leaves beside a cleared
-- `held_since` is cleared when the time is set anew. Going back to that code, its pages start at the time alone.

ALTER TABLE hub.wg_merge_constraints_state ADD COLUMN held_id uuid;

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
        ELSE coalesce(s.held_since, EXCLUDED.since) END,
      held_id = CASE WHEN s.held_since IS NOT NULL THEN s.held_id END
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
      told_seq = NULL,
      held_since = CASE WHEN EXCLUDED.state = 'current' THEN s.held_since
        ELSE coalesce(s.held_since, EXCLUDED.since) END,
      held_id = CASE WHEN s.held_since IS NOT NULL THEN s.held_id END
    -- constraints of another settings event than the selected one leave the workgroup stale, and what is said again
    -- moves no time
    WHERE (s.newest_id IS NULL OR s.newest_seq = EXCLUDED.newest_seq)
      AND (s.newest_seq, s.state) IS DISTINCT FROM (EXCLUDED.newest_seq, EXCLUDED.state);
  RETURN NULL;
END
$$;

UPDATE hub.wg_merge_constraints_state s SET told_seq = NULL
  WHERE s.state <> 'current' AND s.told_seq = s.newest_seq
    AND NOT EXISTS (SELECT 1 FROM hub.notification n WHERE n.kind = 'workgroup.merge_constraints'
      AND n.ref = s.state || ':' || s.newest_seq AND n.wg_id = s.wg_id);
