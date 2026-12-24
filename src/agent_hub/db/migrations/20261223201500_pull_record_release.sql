-- 20261223201500_pull_record_release: the clear facts of a release record (docs/platform/pull-request-records.md, "What a record is", kind `release`)
-- requires: 20261223134000_pull_records
--
-- A release record keeps what the session that prepared a release recorded for the release pull request: the release
-- review or the security review of its head (`agent_hub.operations.release_records`, switches `pull_records` and
-- `pull_records_release`). Clear columns only, on the existing row of `hub.pull_record`; the text of the review is the
-- sealed parameters of the `github.comment` that gave the record, and the hub never opens it. A repository's own
-- release gate keeps reading the records people write by hand; nothing here changes it.
--
-- - `release_type`: what the record records, `release_review` or `security_review`.
-- - `release_outcome`: `pass` or `fail`, as the session that prepared the review gave it.
-- - `release_findings`: the count of findings the review reports against the head (the defects of a release review,
--   the confirmed findings of severity critical, high or medium of a security review), 0 to 1000; a `pass` has none.
-- - `release_base`: the base branch of the release pull request as the hub kept it when the record was stored.
--
-- All four are set exactly for the kind `release` and NULL for every other kind, so every existing row holds the CHECK.
-- Each CHECK names only the value literals of its own columns: `pull_record_release_facts` ties the count and the base
-- to the kind, `pull_record_release_pair` ties the type and the outcome to the count, and `pull_record_release_pass`
-- gives a `pass` no findings.
-- Unique on repository, number, head and type where the kind is `release`: one release record of each type per head,
-- a second one is refused (`release_recorded`), a newer head needs its own. The append-only trigger of the table, its
-- history, its backup rule and its bound stay as they are: the columns are part of the same row, written once.

ALTER TABLE hub.pull_record
  ADD COLUMN release_type text NULL CONSTRAINT pull_record_release_type
    CHECK (release_type IN ('release_review', 'security_review')),
  ADD COLUMN release_outcome text NULL CONSTRAINT pull_record_release_outcome
    CHECK (release_outcome IN ('pass', 'fail')),
  ADD COLUMN release_findings smallint NULL CONSTRAINT pull_record_release_findings
    CHECK (release_findings BETWEEN 0 AND 1000),
  ADD COLUMN release_base text NULL CONSTRAINT pull_record_release_base
    CHECK (octet_length(release_base) BETWEEN 1 AND 255),
  ADD CONSTRAINT pull_record_release_facts CHECK (
    (kind = 'release') = (release_findings IS NOT NULL) AND (kind = 'release') = (release_base IS NOT NULL)
  ),
  ADD CONSTRAINT pull_record_release_pair CHECK (
    (release_findings IS NULL) = (release_type IS NULL) AND (release_findings IS NULL) = (release_outcome IS NULL)
  ),
  ADD CONSTRAINT pull_record_release_pass CHECK (release_outcome IS DISTINCT FROM 'pass' OR release_findings = 0);

CREATE UNIQUE INDEX pull_record_release ON hub.pull_record (repo_id, number, head_sha, release_type)
  WHERE kind = 'release';
