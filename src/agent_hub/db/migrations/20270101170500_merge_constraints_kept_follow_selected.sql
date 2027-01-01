-- 20270101170500_merge_constraints_kept_follow_selected: the stored state of the kept merge constraints follows every write of the kept row by the selected settings event (ADR-1316 D-7)
-- requires: 20270101124100_merge_constraints_dispute_told
--
-- `hub.wg_merge_constraints_state` says what the one kept row of a workgroup (`hub.wg_merge_constraints`) is worth for
-- the settings event its clients select (`newest_seq`, `newest_ts`, `newest_id`). From now on the trigger of the kept
-- row holds that for every write of the row, whoever writes it - the hub's own publication, the hub code of the release
-- before during a rollout, or a restore in either order:
--
-- - the row is `current` or `disputed` only while the kept row is the one of the selected event, or, for a workgroup
--   without a selected event, the one of no event (`scope_seq` 0: the defaults);
-- - a kept row of any other event makes the workgroup `stale` at once. `newest_seq`, `newest_ts` and `newest_id` stay,
--   so the selected event is the same afterwards; `told_seq` is cleared, so the admins are told of it
--   (`agent_hub.notifications.constraints`), and `held_since` starts, so a publication of the selected event's
--   constraints makes the workgroup `current` again and takes the merges refused in between up again
--   (`agent_hub.merging.resume`);
-- - `newest_seq` is 0 wherever no event is selected (`newest_id` NULL), so a kept row of an event with a number is
--   `stale` there until that event arrives in time and is selected: the function of the settings events then reads the
--   kept row of exactly its number, as before.
--
-- What is said again still changes nothing and moves no time. The function of the settings events stays the one of
-- 20270101124100_merge_constraints_dispute_told.
--
-- The existing rows are brought to the same rule below, as the statement of
-- 20270101120000_merge_constraints_selected_event did at its time: a row that is not `stale` though its kept row is of
-- another event than the selected one, or of an event with a number while none is selected, becomes `stale` and is told
-- once; a row without a selected event gets `newest_seq` 0.
--
-- Additive: no column, index or right changes. The previous hub code starts on this schema and reads the row as before.

CREATE OR REPLACE FUNCTION hub.wg_merge_constraints_state_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  own text := CASE WHEN NEW.disputed_at IS NULL THEN 'current' ELSE 'disputed' END;
  holds_since timestamptz := coalesce(NEW.disputed_at, NEW.published_at);
BEGIN
  -- without a stored state no event is selected: only the constraints of no event are worth their own state
  INSERT INTO hub.wg_merge_constraints_state AS s (wg_id, state, newest_seq, since, held_since)
    VALUES (NEW.wg_id, CASE WHEN NEW.scope_seq = 0 THEN own ELSE 'stale' END, 0, holds_since, 'epoch')
    ON CONFLICT (wg_id) DO UPDATE SET
      state = CASE WHEN NEW.scope_seq = CASE WHEN s.newest_id IS NULL THEN 0 ELSE s.newest_seq END THEN own
        ELSE 'stale' END,
      newest_seq = CASE WHEN s.newest_id IS NULL THEN 0 ELSE s.newest_seq END,
      since = EXCLUDED.since,
      told_seq = NULL,
      held_since = CASE
        WHEN NEW.scope_seq = CASE WHEN s.newest_id IS NULL THEN 0 ELSE s.newest_seq END AND own = 'current'
          THEN s.held_since
        ELSE coalesce(s.held_since, EXCLUDED.since) END,
      held_id = CASE WHEN s.held_since IS NOT NULL THEN s.held_id END
    -- what is said again moves no time: constraints of another event for a workgroup that is stale already, and the
    -- same state of the selected event
    WHERE (s.newest_seq, s.state) IS DISTINCT FROM (
      CASE WHEN s.newest_id IS NULL THEN 0 ELSE s.newest_seq END,
      CASE WHEN NEW.scope_seq = CASE WHEN s.newest_id IS NULL THEN 0 ELSE s.newest_seq END THEN own ELSE 'stale' END);
  RETURN NULL;
END
$$;

-- stale since the kept row of the other event was written, as the trigger stores it from now on
WITH other AS (
  SELECT s.wg_id, coalesce(c.disputed_at, c.published_at, s.since) AS since
    FROM hub.wg_merge_constraints_state s
    LEFT JOIN hub.wg_merge_constraints c ON c.wg_id = s.wg_id
    WHERE s.state <> 'stale'
      AND c.scope_seq IS DISTINCT FROM CASE WHEN s.newest_id IS NULL THEN 0 ELSE s.newest_seq END
)
UPDATE hub.wg_merge_constraints_state s
  SET state = 'stale', since = o.since, told_seq = NULL, held_since = coalesce(s.held_since, o.since),
    held_id = CASE WHEN s.held_since IS NOT NULL THEN s.held_id END
  FROM other o
  WHERE o.wg_id = s.wg_id;

-- no event selected: the number of none, and a row told of under its old number stays told
UPDATE hub.wg_merge_constraints_state s
  SET newest_seq = 0, told_seq = CASE WHEN s.told_seq = s.newest_seq THEN 0 ELSE s.told_seq END
  WHERE s.newest_id IS NULL AND s.newest_seq <> 0;
