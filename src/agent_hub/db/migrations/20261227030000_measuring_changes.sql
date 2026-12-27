-- 20261227030000_measuring_changes: the lines of the lists a measuring run changed (ADR-2852)
-- requires: 20261226190000_measuring_placements
--
-- `hub.measuring_row.enter_job_id` is the VM that enters the result of the row, one of at most 200 rows. `was` and
-- `becomes` are the line of the list at the measured commit and the line the repository's own script wrote for it, the
-- values of the two lists the hub keeps already (ADR-2784 point 6) and never the file. A row whose entering VM is done
-- without them was left as it was by that script. `milliseconds` is the duration the VM read from the report of an
-- endpoint, which the pull request names beside a value of production that stays.
--
-- Additive: every new column is empty for the rows there are, and the previous hub code still writes its rows.

ALTER TABLE hub.measuring_row
  ADD COLUMN enter_job_id uuid REFERENCES hub.measuring_job (id),
  ADD COLUMN was          text CHECK (octet_length(was) BETWEEN 1 AND 4096),
  ADD COLUMN becomes      text CHECK (octet_length(becomes) BETWEEN 1 AND 4096),
  ADD COLUMN milliseconds double precision CHECK (milliseconds >= 0),
  ADD CONSTRAINT measuring_row_changed CHECK (num_nonnulls(was, becomes) IN (0, 2)),
  ADD CONSTRAINT measuring_row_entered CHECK (was IS NULL OR enter_job_id IS NOT NULL);
CREATE INDEX measuring_row_enter_job ON hub.measuring_row (enter_job_id) WHERE enter_job_id IS NOT NULL;
-- whether a pull request holds the results of a measuring run (`agent_hub.prflow.measured`), and the runs of one
CREATE INDEX measuring_run_pull ON hub.measuring_run (repo_id, number) WHERE number IS NOT NULL;
