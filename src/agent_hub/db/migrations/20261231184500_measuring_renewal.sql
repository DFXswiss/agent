-- 20261231184500_measuring_renewal: the hub renews rows of develop before they are too old (ADR-2852)
-- requires: 20261226190000_measuring_placements
--
-- measuring_run: a run the hub starts to renew rows that are about to be too old (`agent_hub.measuring.renewal`) has
-- neither a night nor a person. So `measuring_run_cause` refuses only a run that names both. The table holds a few rows
-- per day, so the check of the rows there are takes a moment only.
-- measuring_run_renewal: those runs of a repository, by which the hub counts how often it tried a row already.
--
-- measuring_setting: `renew_hours` is how many hours before a row is too old the hub renews it. Every row, also one
-- written before this migration, gets the default. `given_up` holds the rows that need a person, those the hub starts no
-- further run for and those whose new result waits for a merge, and how many they are, as the pages show them (KONZEPT
-- E-101): the hub writes it when it changed, null before the first time. The trigger of the table's history watches
-- every column.
--
-- Additive: the previous hub code reads a run without a night as one started by hand, writes none with neither cause,
-- and its INSERT into measuring_setting gets the default.

ALTER TABLE hub.measuring_run DROP CONSTRAINT measuring_run_cause;
ALTER TABLE hub.measuring_run
  ADD CONSTRAINT measuring_run_cause CHECK (num_nonnulls(night, started_by) <= 1);
CREATE INDEX measuring_run_renewal ON hub.measuring_run (org_id, repo_id, created_at)
  WHERE night IS NULL AND started_by IS NULL;

ALTER TABLE hub.measuring_setting
  ADD COLUMN renew_hours integer NOT NULL DEFAULT 24 CHECK (renew_hours BETWEEN 4 AND 48),
  ADD COLUMN given_up jsonb;
