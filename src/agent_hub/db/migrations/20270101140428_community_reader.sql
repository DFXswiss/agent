-- 20270101140428_community_reader: the community figures of each reader, stored with every change that moves them (KONZEPT E-101, ADR-4749)
-- requires: 0018_community
-- requires: 0026_agent_own_identity
-- requires: 0036_agent_profiles
--
-- `GET /v1/community`, a page of messages, the read position and a deletion name the reader's figures: the unread
-- messages, the read position, and whether the reader joined and ever posted (14-community.md section 4.1). Each answer
-- counted them from `hub.community_message` and `hub.community_member`; KONZEPT E-101 asks that a value a page shows
-- lies stored. `community_reader` holds them, one row per reader, and an answer reads one row by its key.
--
-- - `reader_id`: the reader. A person is one reader under the person's ID, together with every own-identity agent of the
--   person with full access (connected by the person, or the hosted orchestrator), also a revoked one. The agent of a
--   session reads alone under its own ID. `hub.community_person` names the reader of an ID; it follows
--   `agent_hub.agents.store.person_ids`.
-- - `joined`: an ID of the reader has a row in `hub.community_member`.
-- - `posted`: an ID of the reader wrote a message, also one that was removed.
-- - `last_read_seq`: the furthest read position of the reader's member rows.
-- - `unread`: the messages after it that are not removed and that none of the reader's IDs wrote.
--
-- The row of the nil UUID stands for everybody without a row: position 0, so its `unread` is the number of all messages
-- that are not removed. It exists from the first message on.
--
-- Triggers write the rows in the transaction of the change itself, for every writer, also the previous hub code during a
-- deploy and a restore (enabled always): a join, a move of a read position, a new message and a removal. What moves the
-- figures of many readers (a message, a removal) or creates a row (a join) runs one after the other under the advisory
-- lock 742180126, which the hub's post takes before it assigns the `seq` (`agent_hub.community.store.MESSAGE_LOCK`), so
-- no reader misses a message. A move of a position takes only the reader's own row: it locks it first and counts in a
-- later statement, which sees every message that was counted into the row before.
--
-- The rows of the existing members and authors are filled below, after the triggers exist. Both tables are locked at
-- once, so no change falls between.
--
-- Additive: the previous hub code starts on this schema and ignores the table.

LOCK TABLE hub.community_member, hub.community_message IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE hub.community_reader (
  reader_id     uuid    PRIMARY KEY,
  joined        boolean NOT NULL DEFAULT false,
  posted        boolean NOT NULL DEFAULT false,
  last_read_seq bigint  NOT NULL DEFAULT 0 CHECK (last_read_seq >= 0),
  unread        bigint  NOT NULL DEFAULT 0 CHECK (unread >= 0)
);
REVOKE ALL ON hub.community_reader FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.community_reader TO {writer};

CREATE FUNCTION hub.community_person(principal uuid) RETURNS uuid LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT a.user_id FROM hub.agent a WHERE a.id = principal AND a.own_identity
    AND (a.session_id IS NULL OR EXISTS (SELECT 1 FROM hub.session s JOIN hub.task t ON t.id = s.task_id
      WHERE s.id = a.session_id AND t.agent_profile->>'name' = 'orchestrator'))), principal)
$$;
REVOKE ALL ON FUNCTION hub.community_person(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.community_person(uuid) TO {writer};

CREATE FUNCTION hub.community_reader_member() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  reader uuid := hub.community_person(NEW.user_id);
  read_to bigint;
BEGIN
  IF TG_OP = 'INSERT' THEN
    PERFORM pg_catalog.pg_advisory_xact_lock(742180126);
    INSERT INTO hub.community_reader AS r (reader_id, joined, unread)
      VALUES (reader, true, coalesce((SELECT n.unread FROM hub.community_reader n
        WHERE n.reader_id = '00000000-0000-0000-0000-000000000000'), 0))
      ON CONFLICT (reader_id) DO UPDATE SET joined = true WHERE NOT r.joined;
  END IF;
  SELECT r.last_read_seq INTO read_to FROM hub.community_reader r WHERE r.reader_id = reader FOR UPDATE;
  IF NEW.last_read_seq > read_to THEN
    UPDATE hub.community_reader SET last_read_seq = NEW.last_read_seq,
        unread = (SELECT count(*) FROM hub.community_message m WHERE m.seq > NEW.last_read_seq AND m.deleted_at IS NULL
          AND m.author_id <> ALL (ARRAY(SELECT reader UNION ALL SELECT a.id FROM hub.agent a
            WHERE a.user_id = reader AND hub.community_person(a.id) = reader)))
      WHERE reader_id = reader;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.community_reader_member() FROM PUBLIC;

-- One pass per statement, so a restore, which inserts all messages at once, writes each reader once.
CREATE FUNCTION hub.community_reader_posted() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_catalog.pg_advisory_xact_lock(742180126);
  INSERT INTO hub.community_reader (reader_id) SELECT '00000000-0000-0000-0000-000000000000'
    WHERE EXISTS (SELECT 1 FROM added) ON CONFLICT (reader_id) DO NOTHING;
  INSERT INTO hub.community_reader AS r (reader_id, posted, unread)
    SELECT DISTINCT hub.community_person(a.author_id), true, n.unread FROM added a
      JOIN hub.community_reader n ON n.reader_id = '00000000-0000-0000-0000-000000000000'
    ON CONFLICT (reader_id) DO UPDATE SET posted = true WHERE NOT r.posted;
  WITH written AS MATERIALIZED (
    SELECT a.seq, hub.community_person(a.author_id) AS author FROM added a WHERE a.deleted_at IS NULL
  ), counted AS (
    SELECT r.reader_id, count(*) AS more FROM hub.community_reader r
      JOIN written w ON w.seq > r.last_read_seq AND w.author <> r.reader_id GROUP BY r.reader_id
  )
  UPDATE hub.community_reader r SET unread = r.unread + c.more FROM counted c WHERE r.reader_id = c.reader_id;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.community_reader_posted() FROM PUBLIC;

CREATE FUNCTION hub.community_reader_removed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  author uuid := hub.community_person(NEW.author_id);
BEGIN
  PERFORM pg_catalog.pg_advisory_xact_lock(742180126);
  UPDATE hub.community_reader SET unread = unread - 1 WHERE reader_id <> author AND last_read_seq < NEW.seq;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.community_reader_removed() FROM PUBLIC;

CREATE TRIGGER community_member_reader AFTER INSERT ON hub.community_member
  FOR EACH ROW EXECUTE FUNCTION hub.community_reader_member();
CREATE TRIGGER community_member_reader_moved AFTER UPDATE OF last_read_seq ON hub.community_member
  FOR EACH ROW WHEN (NEW.last_read_seq > OLD.last_read_seq) EXECUTE FUNCTION hub.community_reader_member();
CREATE TRIGGER community_message_reader AFTER INSERT ON hub.community_message
  REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION hub.community_reader_posted();
CREATE TRIGGER community_message_reader_removed AFTER UPDATE OF deleted_at ON hub.community_message
  FOR EACH ROW WHEN (OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL)
  EXECUTE FUNCTION hub.community_reader_removed();
ALTER TABLE hub.community_member ENABLE ALWAYS TRIGGER community_member_reader;
ALTER TABLE hub.community_member ENABLE ALWAYS TRIGGER community_member_reader_moved;
ALTER TABLE hub.community_message ENABLE ALWAYS TRIGGER community_message_reader;
ALTER TABLE hub.community_message ENABLE ALWAYS TRIGGER community_message_reader_removed;

WITH member AS MATERIALIZED (
  SELECT hub.community_person(m.user_id) AS reader, max(m.last_read_seq) AS read_to
    FROM hub.community_member m GROUP BY 1
), writer AS MATERIALIZED (
  SELECT w.author_id, hub.community_person(w.author_id) AS reader
    FROM (SELECT DISTINCT author_id FROM hub.community_message) w
), written AS MATERIALIZED (
  SELECT m.seq, w.reader FROM hub.community_message m JOIN writer w ON w.author_id = m.author_id
    WHERE m.deleted_at IS NULL
), reader AS (
  SELECT reader FROM member UNION SELECT reader FROM writer
  UNION SELECT '00000000-0000-0000-0000-000000000000' WHERE EXISTS (SELECT 1 FROM hub.community_message)
)
INSERT INTO hub.community_reader (reader_id, joined, posted, last_read_seq, unread)
  SELECT r.reader, m.reader IS NOT NULL, EXISTS (SELECT 1 FROM writer w WHERE w.reader = r.reader),
      coalesce(m.read_to, 0),
      (SELECT count(*) FROM written w WHERE w.seq > coalesce(m.read_to, 0) AND w.reader <> r.reader)
    FROM reader r LEFT JOIN member m ON m.reader = r.reader;
