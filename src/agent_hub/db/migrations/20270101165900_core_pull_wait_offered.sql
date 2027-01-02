-- 20270101165900_core_pull_wait_offered: the wait of a pull request keeps how long the guard's notice was on offer before it (ADR-1517 section 10)
-- requires: 20261231071500_core_pull_order_limit
--
-- The guard calls a device silent only after its notice was on offer for ten minutes (`agent_hub.openpulls.store`). Every
-- push to the base keeps the notice back for a moment, and each such moment started the ten minutes anew, so on a busy
-- base a silent device was shown late. The guard now adds up the time between those moments.
--
-- `hub.core_pull_wait.offered_seconds`: how many seconds the next step was free before the present value of `since`, for
-- the newest notice alone and at most the ten minutes (`agent_hub.openpulls.wakes.seen`, `wakes.ordered`). Written only
-- with a change of the row or a new notice, never by a pass that sees what the one before saw.
--
-- The hub does not delete (E-66): every existing row has 0, so its ten minutes begin with `since` as before. The previous
-- hub code names its columns, so it runs unchanged on this schema and leaves the value as it is; the next notice sets it
-- to 0 again.

ALTER TABLE hub.core_pull_wait
  ADD COLUMN offered_seconds integer NOT NULL DEFAULT 0
  CONSTRAINT core_pull_wait_offered CHECK (offered_seconds >= 0);
