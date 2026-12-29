-- 20261229121500_work_placement_scope: what a placed work VM is for, as its source named it (ML-18)
-- requires: 20261222222426_work_placement
--
-- A work start names the scope its source's own executors set (`POST /v1/device/work-start`, `scope`): `run` for the
-- test VM of one `test.run`, `task`, `session` or `browser` for an ordinary work VM. The placement keeps the word of the
-- request that made it (`agent_hub.workplace.store.place`), and the target's orders name it (`work_placements`, `scope`):
-- the target holds an ordinary placed VM to the one-core cap and the bound of its work VMs, a placed test VM to the bound
-- of its test VMs, and samples it with the purpose of that scope (contracts/changes/ML-18-PLACED-VM-SCOPE.md). NULL: no
-- scope was named, by a placement of the previous hub code or a request without it; the target takes it for an ordinary
-- work VM.
--
-- Written once by the insert of the placement and never changed, so the history trigger `work_placement_history` in
-- force, as `20261227192456_work_placement_stopped` created it last, needs no change.
--
-- Additive: one column that may be NULL, without a default, so no row is rewritten and the previous hub code runs on
-- this schema unchanged.

ALTER TABLE hub.work_placement ADD COLUMN scope text
  CONSTRAINT work_placement_scope CHECK (scope IN ('task', 'session', 'browser', 'run'));
