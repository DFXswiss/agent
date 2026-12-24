-- 20261223132236_topic_type_list_version: the version of a topic's list of types, for the optimistic check of its whole-list PUT
-- requires: 20261212172315_issue_types
--
-- `PUT /v1/orgs/{org}/topics/{topic}/types` writes a topic's whole list (`hub.topic_type`, ADR-906 section 2). It now
-- takes the version the caller read (`expected_version`, as the workflows and boards take theirs) and refuses another
-- one with `409 version_conflict`. A topic has no row of its own at the hub (a topic is a sealed event of its
-- organization), and no stored value counts the changes of its list, so this adds one:
--
-- - `hub.topic_type_list`: one row per topic whose list was ever stored, `version` the number of transactions that
--   changed the list - 0, no row, for a topic without a list. A topic ref is unique only within its organization
--   (ADR-906 section 1), so a row is keyed by `(org_id, topic_id)`: the topics of two organizations with the same ref
--   hold two lists with two versions, and a write of one never counts the other's.
-- - The trigger `topic_type_list_version` counts it after every insert and update of `hub.topic_type`, once per
--   transaction (`xact`, the transaction that counted last): whoever writes the list - this hub, the previous hub code
--   during a rollout (ADR-906 section 12, invariant 6), a repair by hand - counts it, so a list changed by a writer that
--   knows no version still moves the version a later check compares with. A save that changes no entry writes no row
--   and so counts nothing (`put_topic_types` returns early for the stored list).
-- - At the highest version (2147483647, the CHECK below) the trigger keeps the version instead of counting past it, so
--   no writer fails on the counter's overflow: this hub changes such a list no more (a PUT that would change it is
--   `409 conflict` `version_exhausted` before its first row, `agent_hub.workitems.store.LIST_VERSION_MAX`), and a
--   write of the previous hub code there is stored with the version unchanged - a caller holding that version then
--   sends a list that differs from the stored one and is refused the same way.
-- - The rows of the lists stored before this migration are counted once here (version 1), AFTER the trigger exists:
--   `CREATE TRIGGER` takes `SHARE ROW EXCLUSIVE` on `hub.topic_type`, so it waits for every open transaction that
--   writes the table (the previous hub code during a rollout, within the runner's `lock_timeout`) and holds every new
--   writer of it until the migration run's transaction commits - one grouped read of `hub.topic_type` and the grants
--   of this file, then the migrations after it in the same run. The count then sees every list committed before
--   the lock, and every later write is counted by the trigger; `ON CONFLICT DO NOTHING` never counts a list twice.
--
-- Nothing is deleted (E-66): `hub.topic_type` keeps every entry, and a counter row only ever grows. The writer of a
-- list holds the organization's configuration lock and the list's rows `FOR UPDATE` before it reads the version, so two
-- saves of one list count one after the other. IDs and numbers only.

CREATE TABLE hub.topic_type_list (
  topic_id uuid    NOT NULL,
  org_id   uuid    NOT NULL,
  version  integer NOT NULL CHECK (version BETWEEN 1 AND 2147483647),
  xact     bigint  NOT NULL,
  PRIMARY KEY (org_id, topic_id)
);

CREATE FUNCTION hub.topic_type_list_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- the list of the entry's own organization's topic (a topic ref is unique only within its organization)
  INSERT INTO hub.topic_type_list AS held (topic_id, org_id, version, xact)
    VALUES (NEW.topic_id, NEW.org_id, 1, txid_current())
    ON CONFLICT (org_id, topic_id) DO UPDATE
      SET version = least(held.version, 2147483646) + 1, xact = EXCLUDED.xact
      WHERE held.xact <> EXCLUDED.xact;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.topic_type_list_version() FROM PUBLIC;
CREATE TRIGGER topic_type_list_version AFTER INSERT OR UPDATE ON hub.topic_type
  FOR EACH ROW EXECUTE FUNCTION hub.topic_type_list_version();

INSERT INTO hub.topic_type_list (topic_id, org_id, version, xact)
  SELECT topic_id, org_id, 1, txid_current() FROM hub.topic_type GROUP BY org_id, topic_id
  ON CONFLICT (org_id, topic_id) DO NOTHING;

REVOKE ALL ON hub.topic_type_list FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.topic_type_list TO {writer};
