-- 20261214072649_boards: the rank of a task and the boards of a topic with their columns and status map (ADR-906 section 3)
-- requires: 20261211180655_workflows
-- requires: 20261212172315_issue_types
--
-- Every column holds an ID, a code of a closed list, a number, a time or the rank, a text of the digits `0-9a-z` the
-- hub computes (02-data-model.md section 2.4.9); the names of a board and its columns and its quick filters are the
-- sealed event `board.profile` of the organization.
--
-- `task.rank` is the position of a task in the one order of its organization (`agent_hub.boards.rank`): unique per
-- organization, compared byte by byte (collation "C"), at most 40 characters and never ending in `0`, so a rank
-- between any two always exists. The migration ranks the existing tasks of each organization by creation (`created_at`,
-- then `id`) with ranks of eight characters spaced evenly (`hub.rank_head`), so every list that orders by rank starts
-- in the order of creation. From then on the trigger `task_rank_assign` ranks every new task, whoever inserts it - this
-- release, the previous hub code during a rollout and after a rollback - and whatever the feature switch says (ADR-906
-- section 12, invariants 6 and 10), with the next value of the sequence `hub.task_rank_seq` (`hub.rank_insert`): above
-- every rank of that form taken or stored before it (an explicit one - a restore - moves the sequence above it,
-- `hub.rank_advance`), never taken twice, and without a lock, so an insert waits for no other writer. A move takes the
-- organization's advisory lock of its ranks (`agent_hub.boards.ranks.RANK_LOCK`) and never a rank at or above the next
-- rank of a new task's form above its gap (`agent_hub.boards.rank.limit`). The uniqueness is the constraint `task_rank_unique`,
-- deferrable and checked at the end of every statement, so a move that spreads the ranks of neighbours
-- (`agent_hub.boards.ranks`) defers it to its commit.
--
-- Cost: the ADD COLUMN takes the ACCESS EXCLUSIVE lock of `hub.task` for the rest of this migration's transaction (no
-- read or write of a task until its commit), the one UPDATE writes a new version of every task row, then SET NOT NULL
-- scans the table and the unique constraint and the two indexes are built - measured 23.2 s for 200 000 tasks on 4
-- CPUs, linear in the number of tasks.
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

CREATE FUNCTION hub.rank_insert(n bigint) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
  -- the rank of a new task from the value `n` of `hub.task_rank_seq` (`agent_hub.boards.rank.inserted`): the head of
  -- `n`, behind `zzzzzzzz` once per 36^7 values it passes; five such tiers, then no rank is left
  IF n < 0 OR n >= 5 * 78364164096 THEN
    RAISE EXCEPTION 'no rank left for a new task' USING ERRCODE = 'check_violation', CONSTRAINT = 'task_rank_exhausted';
  END IF;
  RETURN repeat('zzzzzzzz', (n / 78364164096)::int) || hub.rank_head(n % 78364164096);
END
$$;
REVOKE ALL ON FUNCTION hub.rank_insert(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.rank_insert(bigint) TO {writer};

-- the values of new ranks, one per insert of a task of any organization (`agent_hub.boards.rank.INSERT_STEP` apart);
-- a value is taken without a lock and never twice, so an insert waits for nothing
CREATE SEQUENCE hub.task_rank_seq AS bigint INCREMENT BY 36 MINVALUE 1 NO CYCLE;
REVOKE ALL ON SEQUENCE hub.task_rank_seq FROM PUBLIC;
GRANT USAGE, SELECT ON SEQUENCE hub.task_rank_seq TO {writer};

ALTER TABLE hub.task ADD COLUMN rank text COLLATE "C" NULL;
UPDATE hub.task t SET rank = hub.rank_head(ranked.n * 1296)
FROM (SELECT id, row_number() OVER (PARTITION BY org_id ORDER BY created_at, id) AS n FROM hub.task) ranked
WHERE ranked.id = t.id;
-- the first new rank lies above every rank the migration gave (the largest organization's last head)
SELECT setval(
  'hub.task_rank_seq',
  (SELECT COALESCE(max(n), 0) * 1296 + 1296 FROM (SELECT count(*) AS n FROM hub.task GROUP BY org_id) counted),
  false
);
ALTER TABLE hub.task ALTER COLUMN rank SET NOT NULL;
ALTER TABLE hub.task ADD CONSTRAINT task_rank_form CHECK (rank ~ '^[0-9a-z]{{0,39}}[1-9a-z]$');
ALTER TABLE hub.task ADD CONSTRAINT task_rank_unique UNIQUE (org_id, rank) DEFERRABLE INITIALLY IMMEDIATE;
CREATE INDEX task_topic_rank ON hub.task (topic_id, rank) WHERE topic_id IS NOT NULL;
CREATE INDEX task_wg_rank ON hub.task (wg_id, rank);

CREATE FUNCTION hub.rank_value(r text) RETURNS bigint LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  digits constant text := '0123456789abcdefghijklmnopqrstuvwxyz';
  tier int;
  found bigint := 0;
  digit int;
BEGIN
  -- the value of the sequence whose rank `r` is (`hub.rank_insert`), NULL for a rank of any other form - the twin of
  -- `agent_hub.boards.rank.number`
  IF r IS NULL OR length(r) % 8 <> 0 OR length(r) > 40 OR right(r, 1) <> 'i' THEN
    RETURN NULL;
  END IF;
  tier := length(r) / 8 - 1;
  IF left(r, 8 * tier) <> repeat('z', 8 * tier) THEN
    RETURN NULL;
  END IF;
  FOR i IN 1..7 LOOP
    digit := strpos(digits, substr(r, 8 * tier + i, 1)) - 1;
    IF digit < 0 THEN
      RETURN NULL;
    END IF;
    found := found * 36 + digit;
  END LOOP;
  RETURN tier * 78364164096 + found;
END
$$;
REVOKE ALL ON FUNCTION hub.rank_value(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.rank_value(text) TO {writer};

CREATE FUNCTION hub.rank_advance(n bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  -- move the sequence above the value `n` of a rank of a new task's form written from outside (a restore, an explicit
  -- rank), so the next new task takes a greater rank; the advisory lock 906006 keeps two such writers from setting it
  -- back, a nextval meanwhile only takes a value below
  IF n IS NULL THEN
    RETURN;
  END IF;
  PERFORM pg_advisory_xact_lock(906006);
  IF n + 36 > (SELECT CASE WHEN is_called THEN last_value + 36 ELSE last_value END FROM hub.task_rank_seq) THEN
    PERFORM setval('hub.task_rank_seq', n + 36, false);
  END IF;
END
$$;
REVOKE ALL ON FUNCTION hub.rank_advance(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.rank_advance(bigint) TO {writer};
GRANT UPDATE ON SEQUENCE hub.task_rank_seq TO {writer};

CREATE FUNCTION hub.task_rank_assign() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' AND NEW.rank IS NULL THEN
    -- the next value of the sequence: no lock, no read of other tasks; a move never takes a rank of this form and
    -- never one at or above the next rank of this form above its gap (`agent_hub.boards.rank.limit`), so the new task
    -- stands after every task that stood before it when it took its value
    NEW.rank := hub.rank_insert(nextval('hub.task_rank_seq'));
  ELSE
    -- a rank of a new task's form written from outside: the sequence moves above it (a move never writes one)
    PERFORM hub.rank_advance(hub.rank_value(NEW.rank));
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_rank_assign() FROM PUBLIC;
CREATE TRIGGER task_rank_assign BEFORE INSERT OR UPDATE OF rank ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.task_rank_assign();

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
