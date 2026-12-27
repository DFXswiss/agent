-- 20261226132000_measuring_job_kinds: no VM of a measuring run reads the lists (ADR-2852)
-- requires: 20261226105500_measuring_runs
--
-- The hub holds the two lists of develop itself (ADR-2784), so its job `measuring.plan` plans the VMs of a run in the
-- state `listing`, and the kind `list` of a job is gone. No code ever wrote a row of that kind.

ALTER TABLE hub.measuring_job DROP CONSTRAINT measuring_job_kind_check;
ALTER TABLE hub.measuring_job ADD CONSTRAINT measuring_job_kind_check CHECK (kind IN ('test', 'time', 'enter'));
