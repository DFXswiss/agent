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
-- between any two always exists. A new task's rank is a head (`hub.rank_head`): the moment of its insert in
-- microseconds since 1970 plus its organization's offset (`rank_offset`), as ten base-36 digits and `i`; where that
-- does not pass the organization's last head (`rank_last`), one above it, and the offset rises by the difference, so
-- the next heads follow the clock again. The source is the organization's own row `hub.task_counter`, so no rank
-- depends on another organization. The rank is hub-internal: no answer, audit detail, frame or cursor names one
-- (ADR-906 section 3; section 12, invariant 2). The migration gives every
-- existing task the head of its `created_at`, raised to one above the previous one of its organization where that is
-- not later, and sets each organization's source to its highest head. From then on the trigger `task_rank_assign` ranks every new task, whoever
-- inserts it - this release, the previous hub code during a rollout and after a rollback - and whatever the feature
-- switch says (invariants 6 and 10), on the counter row the insert holds already (`task_number`, which fires first); a
-- head written from outside - a restore, an explicit rank - raises the source to it. A move takes the organization's
-- advisory lock of its ranks (`agent_hub.boards.ranks.RANK_LOCK`) and never a rank at or above the next head above its
-- gap (`agent_hub.boards.rank.limit`). The uniqueness is the constraint `task_rank_unique`, deferrable and checked at
-- the end of every statement, so a move that spreads the ranks of neighbours (`agent_hub.boards.ranks`) defers it to
-- its commit.
--
-- Cost: the ADD COLUMN takes the ACCESS EXCLUSIVE lock of `hub.task` for the rest of this migration's transaction (no
-- read or write of a task until its commit), the one UPDATE (two window functions over the tasks of each organization)
-- writes a new version of every task row, one statement writes each organization's counter row, then SET NOT NULL
-- scans the table and the unique constraint and the two indexes are built - measured 30.2 s for 200 000 tasks of 40
-- organizations on 4 CPUs, on a database holding every earlier migration; linear in the number of tasks.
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
  -- the head of `n` (`agent_hub.boards.rank.head`): ten base-36 digits and the digit `i`; from 36^10 on no head is left
  IF n < 0 OR n >= 3656158440062976 THEN
    RAISE EXCEPTION 'no rank left for a new task' USING ERRCODE = 'check_violation', CONSTRAINT = 'task_rank_exhausted';
  END IF;
  FOR i IN 1..10 LOOP
    result := substr(digits, (rest % 36)::int + 1, 1) || result;
    rest := rest / 36;
  END LOOP;
  RETURN result || 'i';
END
$$;
REVOKE ALL ON FUNCTION hub.rank_head(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.rank_head(bigint) TO {writer};

CREATE FUNCTION hub.rank_value(r text) RETURNS bigint LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  digits constant text := '0123456789abcdefghijklmnopqrstuvwxyz';
  total bigint := 0;
  digit int;
BEGIN
  -- the value whose head `r` is, NULL for a rank of any other form - the twin of `agent_hub.boards.rank.number`
  IF r IS NULL OR length(r) <> 11 OR right(r, 1) <> 'i' THEN
    RETURN NULL;
  END IF;
  FOR i IN 1..10 LOOP
    digit := strpos(digits, substr(r, i, 1)) - 1;
    IF digit < 0 THEN
      RETURN NULL;
    END IF;
    total := total * 36 + digit;
  END LOOP;
  RETURN total;
END
$$;
REVOKE ALL ON FUNCTION hub.rank_value(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.rank_value(text) TO {writer};

-- the last head of each organization, on the row of its task counter: the one source of the ranks of its new tasks,
-- exported and restored with the organization (`agent_hub.backup`)
ALTER TABLE hub.task_counter ADD COLUMN rank_last bigint NULL;
-- how far the organization's heads run ahead of the clock (microseconds): raised when the clock has not passed the last
-- head (a restore onto a clock behind, an explicit head ahead of it, a clock stepped back), so the next heads follow the
-- clock again from there; below the number of heads (36^10), so the trigger's sum of the clock and the offset never
-- passes the type, whoever writes the row
ALTER TABLE hub.task_counter ADD COLUMN rank_offset bigint NOT NULL DEFAULT 0
  CONSTRAINT task_counter_rank_offset CHECK (rank_offset >= 0 AND rank_offset < 3656158440062976);

ALTER TABLE hub.task ADD COLUMN rank text COLLATE "C" NULL;
-- every existing task its head: the moment of its creation in microseconds, raised to one above the previous task of
-- its organization (by `created_at`, then `id`) where that is not later - v(i) = max(at(i), v(i - 1) + 1), computed as
-- n(i) + max over j <= i of (at(j) - n(j))
WITH timed AS (
  SELECT id, org_id, floor(extract(epoch FROM created_at) * 1000000)::bigint AS at,
         row_number() OVER (PARTITION BY org_id ORDER BY created_at, id) AS n
    FROM hub.task
), raised AS (
  SELECT id, n + max(at - n) OVER (PARTITION BY org_id ORDER BY n ROWS UNBOUNDED PRECEDING) AS value FROM timed
)
UPDATE hub.task t SET rank = hub.rank_head(raised.value) FROM raised WHERE raised.id = t.id;
-- each organization's source above its highest head
INSERT INTO hub.task_counter AS counter (org_id, last, rank_last)
  SELECT org_id, coalesce(max(number), 0), max(hub.rank_value(rank)) FROM hub.task GROUP BY org_id
  ON CONFLICT (org_id) DO UPDATE SET rank_last = excluded.rank_last;
ALTER TABLE hub.task ALTER COLUMN rank SET NOT NULL;
ALTER TABLE hub.task ADD CONSTRAINT task_rank_form CHECK (rank ~ '^[0-9a-z]{{0,39}}[1-9a-z]$');
ALTER TABLE hub.task ADD CONSTRAINT task_rank_unique UNIQUE (org_id, rank) DEFERRABLE INITIALLY IMMEDIATE;
CREATE INDEX task_topic_rank ON hub.task (topic_id, rank) WHERE topic_id IS NOT NULL;
CREATE INDEX task_wg_rank ON hub.task (wg_id, rank);

CREATE FUNCTION hub.task_rank_assign() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  prior bigint;
  ahead bigint;
  moment bigint;
  head bigint;
BEGIN
  IF TG_OP = 'INSERT' AND NEW.rank IS NULL THEN
    -- the head of the moment of the insert plus the organization's offset; where that does not pass the organization's
    -- last head, one above it, and the offset rises so that the next heads follow the clock from there. Read and
    -- written on the row of its task counter, which `task_number` (it fires first) holds already for every insert of
    -- the hub; no other lock, no read of other tasks. A move never takes a head and never a rank at or above the next
    -- head above its gap (`agent_hub.boards.rank.limit`), so the new task stands after every task that stood before it
    -- when it took its value.
    -- (a task inserted with its own number has no counter row yet: one is made with that number as the last)
    INSERT INTO hub.task_counter (org_id, last) VALUES (NEW.org_id, greatest(coalesce(NEW.number, 1), 1))
      ON CONFLICT (org_id) DO NOTHING;
    SELECT rank_last, rank_offset INTO prior, ahead FROM hub.task_counter WHERE org_id = NEW.org_id FOR UPDATE;
    IF prior >= 3656158440062975 THEN
      RAISE EXCEPTION 'no rank left for a new task' USING ERRCODE = 'check_violation', CONSTRAINT = 'task_rank_exhausted';
    END IF;
    moment := floor(extract(epoch FROM clock_timestamp()) * 1000000)::bigint;
    head := moment + ahead;
    IF head <= prior THEN
      head := prior + 1;
      ahead := head - moment;
    END IF;
    UPDATE hub.task_counter SET rank_last = head, rank_offset = ahead WHERE org_id = NEW.org_id;
    NEW.rank := hub.rank_head(head);
  ELSE
    -- a head written from outside (a restore, an explicit rank): the organization's last head rises to it, so the next
    -- new task stands after it (a move never writes a head)
    head := hub.rank_value(NEW.rank);
    IF head IS NOT NULL THEN
      UPDATE hub.task_counter SET rank_last = greatest(coalesce(rank_last, -1), head) WHERE org_id = NEW.org_id;
    END IF;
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
