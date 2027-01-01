-- 20270101101200_merge_constraints_dispute_told: a dispute of a settings event whose admins were already told that it is stale is told as well (ADR-1316 D-7)
-- requires: 20261231123425_merge_constraints_notice
-- requires: 20261231214800_merge_constraints_state
--
-- `told_seq` of `hub.wg_merge_constraints_state` named the settings event the admins were told of, whatever the cause,
-- so a dispute after a stale notice of the same event told nobody, though it needs another repair. From now on it names
-- the settings event whose present state they were told of: the trigger that stores a publication or a dispute clears it
-- with every change of the state, in the same transaction. For one settings event the state moves only from `stale` to
-- `current` to `disputed`, and what is said again changes nothing, so no cause is told twice. The condition and the
-- partial index `wg_merge_constraints_state_untold` stay as they are.
--
-- The function is made anew, equal but for the assignment of `told_seq`. A newer settings event needs none: its number
-- is another one than `told_seq`.
--
-- The workgroups disputed by now whose admins were told only that the event is stale are told of the dispute once after
-- the deploy; the notifications (index `notification_kind_ref`) say which.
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
    -- constraints of an older settings event than the newest one leave the workgroup stale, and what is said again
    -- moves no time
    WHERE s.newest_seq <= EXCLUDED.newest_seq
      AND (s.newest_seq, s.state) IS DISTINCT FROM (EXCLUDED.newest_seq, EXCLUDED.state);
  RETURN NULL;
END
$$;

UPDATE hub.wg_merge_constraints_state s SET told_seq = NULL
  WHERE s.state = 'disputed' AND s.told_seq = s.newest_seq
    AND NOT EXISTS (SELECT 1 FROM hub.notification n WHERE n.kind = 'workgroup.merge_constraints'
      AND n.ref = 'disputed:' || s.newest_seq AND n.wg_id = s.wg_id);
