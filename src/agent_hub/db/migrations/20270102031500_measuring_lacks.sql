-- 20270102031500_measuring_lacks: which source a measuring run could not get (ADR-2852 point 19)
-- requires: 20270101113000_measuring_standstill_repairs
--
-- `hub.measuring_run.lacks` is the core repository, the measured one or one beside it, whose source GitHub refused for
-- good, and `lacks_why` the code of that refusal; both or none. The hub ends the open VMs of such a run at once.
-- Additive: the previous hub code neither reads nor writes the columns.

ALTER TABLE hub.measuring_run
  ADD COLUMN lacks     uuid,
  ADD COLUMN lacks_why text CHECK (lacks_why ~ '^[a-z][a-z0-9_]{0,63}$'),
  ADD CONSTRAINT measuring_run_lacks CHECK ((lacks IS NULL) = (lacks_why IS NULL));
