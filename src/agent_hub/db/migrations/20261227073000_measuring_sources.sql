-- 20261227073000_measuring_sources: the source a VM of a measuring run downloads (ADR-2852)
-- requires: 20261227030000_measuring_changes
--
-- `hub.measuring_run.beside` are the core repositories the measured one needs next to it, and `beside_heads` the head of
-- develop of each at the start of the run, in the same order: every VM of a run gets the same commits.
--
-- `hub.measuring_source` is one row per placement of a VM that asked for its source. `wanted` is true from the device's
-- request until the job `measuring.source` has fetched `links`, GitHub's short-lived download links, one per repository;
-- `asked_at` is the first request since the links were there last, `fetched_at` when they were fetched. A link of a
-- private repository lets whoever holds it download that commit for some minutes. So the job empties the links after
-- `sources.FRESH`, the history of the table leaves them out (fourth argument of `hub.keep_row`), and so does the export
-- (`agent_hub.backup.tables.EXCLUDED`).
--
-- Additive: the new columns have a default, so the previous hub code still inserts its rows.

ALTER TABLE hub.measuring_run
  ADD COLUMN beside       uuid[] NOT NULL DEFAULT '{{}}',
  ADD COLUMN beside_heads text[] NOT NULL DEFAULT '{{}}',
  ADD CONSTRAINT measuring_run_beside CHECK (cardinality(beside) = cardinality(beside_heads));

CREATE TABLE hub.measuring_source (
  org_id     uuid        NOT NULL,
  job_id     uuid        NOT NULL REFERENCES hub.measuring_job (id),
  placement  integer     NOT NULL CHECK (placement >= 1),
  wanted     boolean     NOT NULL,
  asked_at   timestamptz NOT NULL,
  links      jsonb,
  fetched_at timestamptz,
  PRIMARY KEY (job_id, placement),
  CONSTRAINT measuring_source_fetched CHECK (links IS NULL OR (NOT wanted AND fetched_at IS NOT NULL))
);
CREATE INDEX measuring_source_wanted ON hub.measuring_source (asked_at) WHERE wanted;
CREATE INDEX measuring_source_links ON hub.measuring_source (fetched_at) WHERE links IS NOT NULL;

CREATE TRIGGER measuring_source_history AFTER UPDATE OR DELETE ON hub.measuring_source
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'job_id,placement', 'links', '', '');
REVOKE ALL ON hub.measuring_source FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.measuring_source TO {writer};
