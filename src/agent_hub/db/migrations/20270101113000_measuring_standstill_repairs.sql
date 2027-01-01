-- 20270101113000_measuring_standstill_repairs: what the hub needs to judge a standstill by its real times (ADR-2852)
-- requires: 20261231083319_measuring_standstill
-- requires: 20261230130300_measuring_bounds_hold
-- requires: 20261227073000_measuring_sources
--
-- `hub.measuring_job.refused_why` is the code of the last refusal (`refused_at`): the hub itself gives a VM back that it
-- has no order for (`no_order`), which is no refusal of a device. `reason` says it only until the next placement.
-- `hub.measuring_run.stands_why` takes that reason.
-- `hub.measuring_run.stands_failed` and `stands_failed_at` say by which error, and since when, the hub cannot write
-- whether the run stands still; the first write that works empties both (`hub.row_history` keeps them, rule E-66).
-- The three indexes find the newest loss, the newest end of a VM and the newest VM that is there of an organization, each
-- by its own time and not by the start of the VM (`agent_hub.measuring.standstill`), once a minute and after an event.
-- They are built plainly: both tables hold some hundred rows a night, so a writer waits for a moment.
-- Additive: the previous hub code neither reads nor writes the columns.

ALTER TABLE hub.measuring_run
  ADD COLUMN stands_failed    text CHECK (stands_failed ~ '^[a-z][a-z0-9_]{0,63}$'),
  ADD COLUMN stands_failed_at timestamptz,
  ADD CONSTRAINT measuring_run_stands_failed CHECK ((stands_failed IS NULL) = (stands_failed_at IS NULL)),
  DROP CONSTRAINT measuring_run_stands_why_check,
  ADD CONSTRAINT measuring_run_stands_why_check
    CHECK (stands_why IN ('not_planned', 'not_published', 'no_task', 'no_device', 'no_order', 'not_started',
                          'not_placed', 'vm_silent', 'unknown'));

ALTER TABLE hub.measuring_job ADD COLUMN refused_why text;

CREATE INDEX measuring_job_lost_at ON hub.measuring_job (org_id, waits_since) WHERE lost_started_at IS NOT NULL;
CREATE INDEX measuring_job_vm_ended ON hub.measuring_job (org_id, ended_at)
  WHERE started_at IS NOT NULL AND ended_at IS NOT NULL;
CREATE INDEX measuring_source_there ON hub.measuring_source (org_id, asked_at);
