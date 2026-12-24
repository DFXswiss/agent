-- 20261223202000_pull_record_visual: the clear facts of a record of the kind `visual_review` (docs/platform/pull-request-records.md, "The visual review as a record")
-- requires: 20261223134000_pull_records
--
-- A visual review of screenshot baselines (ADR-1525) becomes a record of the kind `visual_review`: the reviewing
-- session names it with its `review.verdict`, whose parameters stay sealed (the sealed half), and the hub keeps its
-- clear half in five new columns of `hub.pull_record`. Nothing writes them while the switch `pull_records` of
-- `src/agent_hub/features.json` is off. Clear values only: the reviewed head, a code of a closed list, two counts and
-- a digest; no path, no blob and no image of a baseline.
--
-- - `visual_base_sha`: the earlier head whose code reviews the visual review carries to `head_sha` (never `head_sha`).
-- - `visual_result`: `approved` or `rejected`; an approval names no defect (`visual_defects` 0), a rejection at least
--   one.
-- - `visual_defects`: the defects the visual review found, 0 to 50.
-- - `visual_files`: the number of changed baselines it reviewed, 1 to 100 (`agent_cli.a38_visual.MAX_BASELINES`).
-- - `visual_digest`: the SHA-256 of the changed baselines it reviewed (`agent_cli.a38_visual.files_digest`, 64 hex), so
--   a reader compares exactly the changed baselines while the hub keeps their paths sealed.
--
-- The five are set exactly on a record of the kind `visual_review` (`pull_record_visual_facts` ties four of them to the
-- kind, `pull_record_visual_pair` the result to the defects, so each CHECK names only the value literals of its own
-- columns), and `pull_record_visual_approval` gives an approval no defect; every existing row is of the kind `review`
-- and keeps them NULL. No default, no foreign key and no new index: the newest visual record of a
-- head is read through `pull_record_head` (repository, number, head, kind, time). The table stays append-only.

ALTER TABLE hub.pull_record
  ADD COLUMN visual_base_sha text NULL CHECK (visual_base_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  ADD COLUMN visual_result text NULL CHECK (visual_result IN ('approved', 'rejected')),
  ADD COLUMN visual_defects smallint NULL CHECK (visual_defects BETWEEN 0 AND 50),
  ADD COLUMN visual_files smallint NULL CHECK (visual_files BETWEEN 1 AND 100),
  ADD COLUMN visual_digest text NULL CHECK (visual_digest ~ '^[0-9a-f]{{64}}$'),
  ADD CONSTRAINT pull_record_visual_facts CHECK (
    (kind = 'visual_review') = (visual_base_sha IS NOT NULL) AND (kind = 'visual_review') = (visual_defects IS NOT NULL)
    AND (kind = 'visual_review') = (visual_files IS NOT NULL) AND (kind = 'visual_review') = (visual_digest IS NOT NULL)
    AND (visual_base_sha IS NULL OR visual_base_sha <> head_sha)
  ),
  ADD CONSTRAINT pull_record_visual_pair CHECK ((visual_defects IS NULL) = (visual_result IS NULL)),
  ADD CONSTRAINT pull_record_visual_approval CHECK (
    visual_result IS NULL OR (visual_result = 'approved') = (visual_defects = 0)
  );
