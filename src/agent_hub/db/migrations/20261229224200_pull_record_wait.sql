-- 20261229224200_pull_record_wait: the time a verdict that waits for an observation of the hub first came (ADR-4405)
--
-- `pull_record_wait`: when a verdict that names another head than the hub keeps first came, by its operation, in the
-- hub's own time. The registration itself is rolled back while it waits, so the row names an operation the hub may not
-- hold and has no reference. Written once, never changed.
--
-- Additive: the previous hub code neither reads nor writes the table.

CREATE TABLE hub.pull_record_wait (
  operation_id  uuid         PRIMARY KEY,
  org_id        uuid         NOT NULL,
  first_at      timestamptz  NOT NULL
);

REVOKE ALL ON hub.pull_record_wait FROM PUBLIC;
GRANT SELECT, INSERT ON hub.pull_record_wait TO {writer};

CREATE TRIGGER pull_record_wait_no_change BEFORE UPDATE OR DELETE ON hub.pull_record_wait
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER pull_record_wait_no_truncate BEFORE TRUNCATE ON hub.pull_record_wait
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.pull_record_wait ENABLE ALWAYS TRIGGER pull_record_wait_no_change;
ALTER TABLE hub.pull_record_wait ENABLE ALWAYS TRIGGER pull_record_wait_no_truncate;
