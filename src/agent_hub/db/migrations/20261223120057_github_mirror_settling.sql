-- 20261223120057_github_mirror_settling: the settling time of the mirror's comparison: held differences, their count when settled, and the held rows' partial index (ADR-2032 S3a follow-up)
-- requires: 20261222201947_github_mirror
--
-- The comparison of S3a (`agent_hub.ghmirror.compare`) counted every difference at the moment it saw it, so the
-- seconds in which the pull reader and the projector learn of the same change of GitHub at different moments were
-- counted too, and no day could be told clean. Now a difference of the causes `mirror_behind` and `core_behind` that a
-- delivery in flight explains is first held: `gh_compare.held_since` says since when; it is counted as a difference
-- only when it has lasted longer than the settling time (`compare.SETTLE_MAX_SECONDS`), and counted as `settled`
-- (`gh_count`, outcome `settled`, name the subject) when it returns to `equal` first. The running totals gain the
-- figure `held` (the held rows by subject and cause, a gauge), moved in the same statement as the rows.
--
-- `gh_compare_held` is the partial index of the held rows: each pass of the comparison reads the held rows whose
-- settling time ran out by it (`compare.DUE`), whatever the walk's position, and no other row.
--
-- The checks of `gh_count.outcome` and `gh_total.figure` are replaced NOT VALID, like every earlier change of a kind
-- list: every existing row has an old value. The check of the held cause is NOT VALID as well: every existing row has
-- `held_since` NULL. Additive: the previous hub code starts on this schema (it writes no `held_since` and reads none);
-- no table is added, so the tables `agent-hub rebuild-projections` locks are unchanged (`agent_hub.backup.rebuild`
-- reads them from the catalogue), and the classes of history, bounds and backup of the three tables stay.

ALTER TABLE hub.gh_compare ADD COLUMN held_since timestamptz;
ALTER TABLE hub.gh_compare ADD CONSTRAINT gh_compare_held_cause
  CHECK (held_since IS NULL OR cause IN ('mirror_behind', 'core_behind')) NOT VALID;
CREATE INDEX gh_compare_held ON hub.gh_compare (subject, held_since) WHERE held_since IS NOT NULL;

ALTER TABLE hub.gh_count DROP CONSTRAINT gh_count_outcome_check;
ALTER TABLE hub.gh_count ADD CONSTRAINT gh_count_outcome_check CHECK (outcome IN (
  'projected', 'skipped', 'failed', 'unreadable', 'tie', 'pull', 'review', 'settled'))
  NOT VALID;

ALTER TABLE hub.gh_total DROP CONSTRAINT gh_total_figure_check;
ALTER TABLE hub.gh_total ADD CONSTRAINT gh_total_figure_check CHECK (figure IN ('count', 'difference', 'reason', 'held'))
  NOT VALID;
