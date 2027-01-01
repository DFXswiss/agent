-- 20270101124100_merge_constraints_dispute_told: a dispute of a settings event whose admins were already told that it is stale is told as well (ADR-1316 D-7)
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
-- The function is that of 20270101120000_merge_constraints_selected_event, equal but for the assignment of `told_seq`.
-- The function of the settings events, `hub.wg_merge_constraints_state_event`, stays as that migration made it: an event
-- is inserted once and never selected again after a later one, so `told_seq` can hold its number before it arrives only
-- when a restore wrote its disputed constraints first and the admins were told of that dispute. Clearing it there would
-- tell them twice.
--
-- The workgroups whose admins were told of the selected event by now, but not of its present state, are told of that
-- state once after the deploy; the notifications (index `notification_kind_ref`) say which.
--
-- Additive: the previous hub code starts on this schema, and its own condition then tells of a dispute too.

CREATE OR REPLACE FUNCTION hub.wg_merge_constraints_state_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  worth text := CASE WHEN NEW.disputed_at IS NULL THEN 'current' ELSE 'disputed' END;
BEGIN
  INSERT INTO hub.wg_merge_constraints_state AS s (wg_id, state, newest_seq, since, held_since)
    VALUES (NEW.wg_id, worth, NEW.scope_seq, coalesce(NEW.disputed_at, NEW.published_at), 'epoch')
    ON CONFLICT (wg_id) DO UPDATE SET state = EXCLUDED.state, newest_seq = EXCLUDED.newest_seq, since = EXCLUDED.since,
      told_seq = NULL,
      held_since = CASE WHEN EXCLUDED.state = 'current' THEN s.held_since
        ELSE coalesce(s.held_since, EXCLUDED.since) END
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
