-- 20270102124500_ci_wait_since: since when a CI check waits at its controller for room (ADR-2852)
-- requires: 20261230110000_measuring_capacity_bound
--
-- A CI check that found no device with room stays with the CI controller of its device, which asks the hub for room again
-- every few seconds and hands the check over only after a yes, so its request never tells how long it waited. The room
-- kept for the measuring VMs (`agent_hub.measuring.share`) holds a check back for 10 minutes at most, which needs that
-- time.
--
-- ci_wait_since: one row per controller's device, workgroup and size of the VM, as in `hub.ci_wait`. `since` is when the
-- hub first had no room, `asked_at` the newest question of this wait: the wait stands while the question before is
-- younger than 60 seconds, else it begins anew. NULL once such a check has its device (`agent_hub.ciplace.store`). IDs, a
-- number and two times only; never deleted (E-66), and no version of it is kept, as for `hub.ci_wait`.
--
-- Additive, and a table of its own rather than a column of `hub.ci_wait`: all pending migrations run in one transaction,
-- and a change of that table would lock it until its end, while every question for room writes it and every placement of a
-- measuring VM reads it. This one locks no table that a running hub uses, so it waits for nobody; a foreign key would
-- lock `hub.device` in the same way, so there is none. The previous hub code neither reads nor writes the table.

CREATE TABLE hub.ci_wait_since (
  source_id uuid        NOT NULL,
  wg_id     uuid        NOT NULL,
  cpus      integer     NOT NULL CHECK (cpus BETWEEN 1 AND 64),
  since     timestamptz,
  asked_at  timestamptz NOT NULL,
  PRIMARY KEY (source_id, wg_id, cpus)
);
REVOKE ALL ON hub.ci_wait_since FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.ci_wait_since TO {writer};
