-- 20261214072649_boards: the rank of a task and the boards of a topic with their columns and status map (ADR-906 section 3)
-- requires: 20261211180655_workflows
-- requires: 20261212172315_issue_types
--
-- Every column holds an ID, a code of a closed list, a number, a time or the rank, a text of the digits `0-9a-z` the
-- hub computes (02-data-model.md section 2.4.8); the names of a board and its columns and its quick filters are the
-- sealed event `board.profile` of the organization.
--
-- `task.rank` is the position of a task in the one order of its organization (`agent_hub.boards.rank`): unique per
-- organization, compared byte by byte (collation "C"), at most 40 characters and never ending in `0`, so a rank
-- between any two always exists. The migration ranks the existing tasks of each organization by creation (`created_at`,
-- then `id`) with ranks of eight characters spaced evenly (`hub.rank_head`), so every list that orders by rank starts
-- in the order of creation. From then on the trigger `task_rank_assign` ranks every new task after the last of its
-- organization, whoever inserts it - this release, the previous hub code during a rollout and after a rollback - and
-- whatever the feature switch says (ADR-906 section 12, invariants 6 and 10). It takes the organization's advisory lock
-- of its ranks (`agent_hub.boards.store.RANK_LOCK`, place 2b of the one lock order
-- `agent_hub.workitems.store.LOCK_ORDER`) before it reads the last rank, so two inserts of one organization are ranked
-- one after the other; the paths of this release hold it already. The uniqueness is the constraint
-- `task_rank_unique`, deferrable and checked at the end of every statement, so the one statement that spreads the
-- ranks of neighbours (`agent_hub.boards.store`) passes through no state the constraint refuses.
--
-- `board` is a configured board of a topic: its mode (`scrum` or `kanban`), its swimlane (`none`, `assignee`, `epic`,
-- `urgency`), its place among the boards of the topic and its version. `board_column` is a column of a board with its
-- place and its WIP limit (`wip_max`, NULL: none), `board_column_status` one status a column shows: a default status
-- by its category (`category`), any other status by its ID (`status_id`), so the columns of the default statuses
-- survive every change of a topic's workflow. A status stands in at most one column of a board at a time; a changed
-- map ends the row (`ended_at`) and adds a new one. A topic without a board row has a board all the same, computed
-- from its workflow (`agent_hub.boards.store`), which needs no row.
--
-- `hub.board_status_key` is the status a task of a topic stands in by the stored configuration alone, as
-- `agent_hub.workflows.store.final_status` answers it (a test compares both), written as a board's map writes it: the
-- category for a default status, the ID for any other. A task whose status goes and that waits for the job
-- `workflows.moves` is so placed where its move takes it.
--
-- Nothing is deleted (rule E-66): a board and a column are archived, a status of a column is ended, and every
-- overwritten value is kept in `hub.row_history` - the rank of a task included (`task_history_rank`, created after the
-- ranks of the existing tasks are set, so the migration writes no history row).

CREATE FUNCTION hub.rank_head(n bigint) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  digits constant text := '0123456789abcdefghijklmnopqrstuvwxyz';
  result text := '';
  rest bigint := n;
BEGIN
  -- the rank of the head `n` (`agent_hub.boards.rank.head`): seven base-36 digits and the digit `i`
  FOR i IN 1..7 LOOP
    result := substr(digits, (rest % 36)::int + 1, 1) || result;
    rest := rest / 36;
  END LOOP;
  RETURN result || 'i';
END
$$;
REVOKE ALL ON FUNCTION hub.rank_head(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.rank_head(bigint) TO {writer};

CREATE FUNCTION hub.rank_after(last text) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  digits constant text := '0123456789abcdefghijklmnopqrstuvwxyz';
  head text;
  n bigint := 0;
  prefix text := '';
  digit int := 0;
BEGIN
  -- the rank after `last` (`agent_hub.boards.rank.after`): the next head of `STEP` (1296) when it has seven digits,
  -- else the midpoint between `last` and the end of all ranks
  IF last IS NULL THEN
    RETURN hub.rank_head(1296);
  END IF;
  head := rpad(substr(last, 1, 7), 7, '0');
  FOR i IN 1..7 LOOP
    n := n * 36 + strpos(digits, substr(head, i, 1)) - 1;
  END LOOP;
  n := (n / 1296 + 1) * 1296;
  IF n < 78364164096 THEN
    RETURN hub.rank_head(n);
  END IF;
  FOR i IN 1..length(last) LOOP
    digit := strpos(digits, substr(last, i, 1)) - 1;
    EXIT WHEN digit < 35;
    prefix := prefix || 'z';
    digit := 0;
  END LOOP;
  RETURN prefix || substr(digits, (digit + 36) / 2 + 1, 1);
END
$$;
REVOKE ALL ON FUNCTION hub.rank_after(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.rank_after(text) TO {writer};

ALTER TABLE hub.task ADD COLUMN rank text COLLATE "C" NULL;
UPDATE hub.task t SET rank = hub.rank_head(ranked.n * 1296)
FROM (SELECT id, row_number() OVER (PARTITION BY org_id ORDER BY created_at, id) AS n FROM hub.task) ranked
WHERE ranked.id = t.id;
ALTER TABLE hub.task ALTER COLUMN rank SET NOT NULL;
ALTER TABLE hub.task ADD CONSTRAINT task_rank_form CHECK (rank ~ '^[0-9a-z]{{0,39}}[1-9a-z]$');
ALTER TABLE hub.task ADD CONSTRAINT task_rank_unique UNIQUE (org_id, rank) DEFERRABLE INITIALLY IMMEDIATE;
CREATE INDEX task_topic_rank ON hub.task (topic_id, rank) WHERE topic_id IS NOT NULL;
CREATE INDEX task_wg_rank ON hub.task (wg_id, rank);

CREATE FUNCTION hub.task_rank_assign() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.rank IS NULL THEN
    -- the organization's lock of its ranks (`agent_hub.boards.store.RANK_LOCK`): two inserts, or an insert and a move,
    -- of one organization read the last rank one after the other and never take the same one
    PERFORM pg_advisory_xact_lock(906005, hashtext(NEW.org_id::text));
    NEW.rank := hub.rank_after((SELECT max(t.rank) FROM hub.task t WHERE t.org_id = NEW.org_id));
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_rank_assign() FROM PUBLIC;
CREATE TRIGGER task_rank_assign BEFORE INSERT ON hub.task FOR EACH ROW EXECUTE FUNCTION hub.task_rank_assign();

CREATE TABLE hub.board (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  topic_id    uuid        NOT NULL,
  mode        text        NOT NULL CHECK (mode IN ('scrum', 'kanban')),
  swimlane    text        NOT NULL CHECK (swimlane IN ('none', 'assignee', 'epic', 'urgency')),
  position    integer     NOT NULL CHECK (position >= 0),
  version     integer     NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_by  uuid        NOT NULL,
  created_at  timestamptz NOT NULL,
  updated_by  uuid        NOT NULL,
  updated_at  timestamptz NOT NULL,
  archived_at timestamptz NULL
);
CREATE INDEX board_topic ON hub.board (topic_id, position, id);
CREATE INDEX board_org ON hub.board (org_id, id);

CREATE TABLE hub.board_column (
  id          uuid        PRIMARY KEY,
  board_id    uuid        NOT NULL REFERENCES hub.board (id),
  org_id      uuid        NOT NULL,
  position    integer     NOT NULL CHECK (position >= 0),
  wip_max     integer     NULL CHECK (wip_max BETWEEN 1 AND 9999),
  archived_at timestamptz NULL
);
CREATE INDEX board_column_board ON hub.board_column (board_id, position, id);

CREATE TABLE hub.board_column_status (
  id        uuid        PRIMARY KEY,
  board_id  uuid        NOT NULL REFERENCES hub.board (id),
  column_id uuid        NOT NULL REFERENCES hub.board_column (id),
  org_id    uuid        NOT NULL,
  status_id uuid        NULL REFERENCES hub.workflow_status (id),
  category  text        NULL CHECK (category IN ('todo', 'inProgress', 'completed')),
  added_at  timestamptz NOT NULL,
  ended_at  timestamptz NULL,
  CONSTRAINT board_column_status_key CHECK ((status_id IS NULL) <> (category IS NULL))
);
CREATE UNIQUE INDEX board_column_status_one ON hub.board_column_status
  (board_id, COALESCE(status_id::text, category)) WHERE ended_at IS NULL;
CREATE INDEX board_column_status_column ON hub.board_column_status (column_id, id) WHERE ended_at IS NULL;
CREATE INDEX board_column_status_status ON hub.board_column_status (status_id) WHERE ended_at IS NULL;

CREATE FUNCTION hub.board_status_key(topic uuid, status uuid, category text) RETURNS text LANGUAGE sql STABLE AS $$
  SELECT COALESCE((
    SELECT CASE WHEN f.category_default THEN f.category ELSE f.id::text END
      FROM hub.workflow_status f
     WHERE f.id = (
       SELECT CASE WHEN s.workflow_id IS NOT DISTINCT FROM w.workflow_id
                   THEN CASE WHEN s.archived_at IS NULL THEN s.id ELSE s.move_to END
                   ELSE (w.mapping ->> s.id::text)::uuid END
         FROM hub.workflow_status s LEFT JOIN hub.topic_workflow w ON w.topic_id = topic
        WHERE s.id = status)
  ), category)
$$;
REVOKE ALL ON FUNCTION hub.board_status_key(uuid, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.board_status_key(uuid, uuid, text) TO {writer};

CREATE TRIGGER board_history AFTER UPDATE OR DELETE ON hub.board
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER board_column_history AFTER UPDATE OR DELETE ON hub.board_column
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER board_column_status_history AFTER UPDATE OR DELETE ON hub.board_column_status
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER task_history_rank AFTER UPDATE ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'rank', '');

REVOKE ALL ON hub.board, hub.board_column, hub.board_column_status FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.board, hub.board_column, hub.board_column_status TO {writer};
