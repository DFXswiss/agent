-- 20261221202327_task_followers_set_based: The sub-tasks that follow their parent to another topic are moved, kept and numbered per statement (V39)
-- requires: 20261212172315_issue_types
-- requires: 20261216070634_task_history_when
-- requires: 20261216091619_sprints
-- requires: 20261219004512_task_close_triggers
--
-- A move of a task to another topic moves its sub-tasks with it (the trigger `task_subtask_topic`, ADR-906 section 2).
-- Until now the trigger ran one update of the sub-tasks, and every moved row ran its own triggers: `task_tree` (the
-- lock of the trees, the parent read, the level checks), `task_key_assign` (the end of its key with the history row of
-- `task_key_history`, the counter of the new topic raised by one, its new key), the history triggers of `hub.task`
-- and `task_subtask_topic` once more, each a call with statements of its own. A story with 500 sub-tasks (the most a
-- parent holds, `agent_hub.workitems.task_fields.CHILDREN_MAX`) took over 100 ms in this one update (ADR-1191, rule
-- E-87; `docs/platform/hub-call-inventory.md`, V39).
--
-- `task_subtask_topic` now does that work per statement: one statement locks the sub-tasks (in the order the update
-- of the trigger before took them: the index `task_parent`, newest first), moves them, ends their keys in other
-- topics and writes every history row their row triggers wrote - per sub-task in that order, per sub-task first the
-- rows of the history triggers of `hub.task` in the order of their names, then the one of its ended key -, then one
-- update raises the counter of the new topic by the number of sub-tasks without a key in it, and one insert gives
-- them the numbers in that order. A topic whose numbers would pass the highest key number is refused as before
-- (`task_key_exhausted`; the whole statement is rolled back either way). The sub-tasks' rows still run `task_status`,
-- `task_workflow_status` and `task_tree_sprint` (they set the values the move changes: the status of the new topic's
-- workflow, the sprint); the history rows name what they changed.
--
-- While it runs, the triggers whose work it took over - `task_tree`, `task_key_assign`, `task_subtask_topic`, the
-- history triggers of `hub.task` and `task_key_history` - skip the rows it writes: the trigger sets the setting
-- `hub.task_follow` for the transaction and clears it again, and each of them has the condition that the setting is
-- not `on` or that the statement runs as the role that opened the session. The function runs as its owner (SECURITY
-- DEFINER, as `hub.keep_row()`, which writes `hub.row_history` that the hub's role may not write); so the role of the
-- hub cannot skip a trigger by setting `hub.task_follow` itself (its statements run as the session's role), and a
-- session of the owner runs the update and the row triggers as before. `task_tree` changes nothing on a moved
-- sub-task (its parent, type and workgroup stay; its topic is the parent's) but its colour, which the update clears as
-- the trigger did; the lock of the trees and of the keys is held already (the parent's own `task_tree` and
-- `task_key_assign` took them), `LOCK_ORDER` of `agent_hub.workitems.store`.
--
-- What is stored stays the same: the rows of the sub-tasks, their keys, the counter and the rows of `hub.row_history`
-- in their order (`tests/platform/hub/workitems/test_followers.py` compares the request with these triggers and with
-- the ones before them, on the same state). The list of history triggers the function writes for is compared with
-- `agent_hub.storage.history.HISTORY` by that test.
--
-- Cost: no row is rewritten; each DROP and CREATE TRIGGER takes the SHARE ROW EXCLUSIVE lock of `hub.task` or
-- `hub.task_key` for the rest of the migration's transaction, which is short.

CREATE OR REPLACE FUNCTION hub.task_subtask_topic() RETURNS trigger LANGUAGE plpgsql
  SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  numbered uuid[];
  wanted bigint;
  given bigint;
BEGIN
  IF NEW.topic_id IS NOT DISTINCT FROM OLD.topic_id THEN
    RETURN NULL;
  END IF;
  IF current_user = session_user THEN
    -- a session of the owner: the row triggers skip nothing for it, so they do the work row by row, as before
    UPDATE hub.task SET topic_id = NEW.topic_id
      WHERE parent_id = NEW.id AND issue_type IN ('subtask', 'custom')
        AND hub.task_level(issue_type, type_id) = 'subtask' AND topic_id IS DISTINCT FROM NEW.topic_id;
    RETURN NULL;
  END IF;
  -- the organization's lock of its keys (`agent_hub.workitems.store.KEY_LOCK`), held already by the parent's
  -- `task_key_assign` (advisory locks are re-entrant)
  PERFORM pg_advisory_xact_lock(906002, hashtext(NEW.org_id::text));
  PERFORM set_config('hub.task_follow', 'on', true);
  WITH found AS MATERIALIZED (
    SELECT t.* FROM hub.task t
      WHERE t.parent_id = NEW.id AND t.issue_type IN ('subtask', 'custom')
        AND hub.task_level(t.issue_type, t.type_id) = 'subtask' AND t.topic_id IS DISTINCT FROM NEW.topic_id
      ORDER BY t.created_at DESC, t.id DESC
      FOR UPDATE OF t
  ), followed AS (
    UPDATE hub.task t SET topic_id = NEW.topic_id, color = NULL
      FROM found o WHERE t.id = o.id
      RETURNING t.id, t.created_at, to_jsonb(o) AS old_row, to_jsonb(t) AS new_row
  ), diffed AS MATERIALIZED (
    -- the old value of every column the update changed, the triggers' changes included (`hub.keep_row()`)
    SELECT f.id, f.created_at, (
        SELECT jsonb_object_agg(e.key, e.value) FROM jsonb_each(f.old_row) e
          WHERE e.value IS DISTINCT FROM f.new_row -> e.key
      ) AS changed
      FROM followed f
  ), ended AS (
    UPDATE hub.task_key k SET ended_at = date_trunc('milliseconds', now())
      FROM followed f WHERE k.task_id = f.id AND k.ended_at IS NULL AND k.topic_id IS DISTINCT FROM NEW.topic_id
      RETURNING k.task_id, k.topic_id, k.number, k.org_id, f.created_at
  ), kept AS (
    INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
    SELECT w.table_name, 'update', w.row_key, w.kept, w.sel_kind, w.sel_id FROM (
      -- the history triggers of `hub.task` in the order of their names, with their watched columns
      SELECT f.created_at, f.id, g.place, 'task' AS table_name, jsonb_build_object('id', f.id) AS row_key,
          (SELECT jsonb_object_agg(e.key, e.value) FROM jsonb_each(f.changed) e WHERE e.key = ANY (g.watched)) AS kept,
          'task' AS sel_kind, f.id AS sel_id
        FROM diffed f CROSS JOIN (VALUES
          (1, '{moved_at,move_after_turn}'::text[]),
          (2, '{start_date,due_date}'),
          (3, '{rank}'),
          (4, '{sprint_id,points}'),
          (5, '{estimate_seconds,remaining_seconds}'),
          (6, '{issue_type,type_id,parent_id,color,topic_id}'),
          (7, '{status_id,resolution_id}')
        ) AS g(place, watched)
      UNION ALL
      -- `task_key_history` of the ended key, which `task_key_assign` ended after the history triggers ran
      SELECT e.created_at, e.task_id, 8, 'task_key', jsonb_build_object('topic_id', e.topic_id, 'number', e.number),
          '{"ended_at": null}'::jsonb, 'org', e.org_id
        FROM ended e
    ) w
    WHERE w.kept IS NOT NULL
    ORDER BY w.created_at DESC, w.id DESC, w.place
  )
  SELECT array_agg(f.id ORDER BY f.created_at DESC, f.id DESC) INTO numbered FROM followed f
    WHERE NEW.topic_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM hub.task_key k WHERE k.task_id = f.id AND k.ended_at IS NULL AND k.topic_id = NEW.topic_id
    );
  PERFORM set_config('hub.task_follow', '', true);
  wanted := coalesce(cardinality(numbered), 0);
  IF wanted = 0 THEN
    RETURN NULL;
  END IF;
  UPDATE hub.topic_key_counter SET last = last + wanted WHERE topic_id = NEW.topic_id AND last <= 999999999 - wanted
    RETURNING last INTO given;
  IF given IS NULL AND EXISTS (SELECT 1 FROM hub.topic_key_counter WHERE topic_id = NEW.topic_id) THEN
    -- the topic's numbers would pass the highest key number (`agent_hub.workitems.store.KEY_NUMBER_MAX`): as
    -- `task_key_assign`, which refused at the first sub-task beyond it; the route answers `409 conflict`
    RAISE EXCEPTION 'the keys of topic % are exhausted', NEW.topic_id
      USING ERRCODE = 'check_violation', CONSTRAINT = 'task_key_exhausted';
  END IF;
  IF given IS NOT NULL THEN
    INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at)
      SELECT NEW.topic_id, given - wanted + m.place, m.id, NEW.org_id, date_trunc('milliseconds', now())
        FROM unnest(numbered) WITH ORDINALITY AS m(id, place) ORDER BY m.place;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.task_subtask_topic() FROM PUBLIC;

DROP TRIGGER task_subtask_topic ON hub.task;
CREATE TRIGGER task_subtask_topic AFTER UPDATE OF topic_id ON hub.task
  FOR EACH ROW WHEN (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user)
  EXECUTE FUNCTION hub.task_subtask_topic();

DROP TRIGGER task_key_assign ON hub.task;
CREATE TRIGGER task_key_assign AFTER INSERT OR UPDATE OF topic_id ON hub.task
  FOR EACH ROW WHEN (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user)
  EXECUTE FUNCTION hub.task_key_assign();

DROP TRIGGER task_tree ON hub.task;
CREATE TRIGGER task_tree BEFORE INSERT OR UPDATE OF parent_id, issue_type, type_id, topic_id, wg_id, color ON hub.task
  FOR EACH ROW WHEN (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user)
  EXECUTE FUNCTION hub.task_tree();

DROP TRIGGER task_key_history ON hub.task_key;
CREATE TRIGGER task_key_history AFTER DELETE OR UPDATE ON hub.task_key
  FOR EACH ROW WHEN (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user)
  EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'topic_id,number', '', '', '');

DROP TRIGGER task_history ON hub.task;
CREATE TRIGGER task_history AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN ((OLD.moved_at IS DISTINCT FROM NEW.moved_at OR OLD.move_after_turn IS DISTINCT FROM NEW.move_after_turn)
    AND (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user))
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'moved_at,move_after_turn', '');

DROP TRIGGER task_history_dates ON hub.task;
CREATE TRIGGER task_history_dates AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN ((OLD.start_date IS DISTINCT FROM NEW.start_date OR OLD.due_date IS DISTINCT FROM NEW.due_date)
    AND (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user))
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'start_date,due_date', '');

DROP TRIGGER task_history_rank ON hub.task;
CREATE TRIGGER task_history_rank AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN (OLD.rank IS DISTINCT FROM NEW.rank
    AND (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user))
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'rank', '');

DROP TRIGGER task_history_sprint ON hub.task;
CREATE TRIGGER task_history_sprint AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN ((OLD.sprint_id IS DISTINCT FROM NEW.sprint_id OR OLD.points IS DISTINCT FROM NEW.points)
    AND (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user))
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'sprint_id,points', '');

DROP TRIGGER task_history_time ON hub.task;
CREATE TRIGGER task_history_time AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN ((OLD.estimate_seconds IS DISTINCT FROM NEW.estimate_seconds
    OR OLD.remaining_seconds IS DISTINCT FROM NEW.remaining_seconds)
    AND (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user))
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'estimate_seconds,remaining_seconds', '');

DROP TRIGGER task_history_tree ON hub.task;
CREATE TRIGGER task_history_tree AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN ((OLD.issue_type IS DISTINCT FROM NEW.issue_type OR OLD.type_id IS DISTINCT FROM NEW.type_id
    OR OLD.parent_id IS DISTINCT FROM NEW.parent_id OR OLD.color IS DISTINCT FROM NEW.color
    OR OLD.topic_id IS DISTINCT FROM NEW.topic_id)
    AND (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user))
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'issue_type,type_id,parent_id,color,topic_id', '');

DROP TRIGGER task_history_workflow ON hub.task;
CREATE TRIGGER task_history_workflow AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN ((OLD.status_id IS DISTINCT FROM NEW.status_id OR OLD.resolution_id IS DISTINCT FROM NEW.resolution_id)
    AND (current_setting('hub.task_follow', true) IS DISTINCT FROM 'on' OR current_user = session_user))
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'status_id,resolution_id', '');
