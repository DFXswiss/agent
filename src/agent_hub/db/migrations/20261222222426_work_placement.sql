-- 20261222222426_work_placement: A work VM placed on any eligible device: placements of kind work in hub.run_placement (ML-18, ADR-1774 V1)
-- requires: 20261219103000_run_placement
--
-- ML-18 of docs/platform/runner-host-inventory.md, second part (ADR-1774 V1, V3 and V4, ADR-2020 D-2020-13): behind
-- the switch `work_vm_anywhere` a work start of kind `work` - the work VM and the browser VM of a session - is placed on
-- any eligible device with room (`agent_hub.workplace.store`), the session's own device one candidate among the others.
-- Each placement is one row of the placement record of #1776 with the kind `work`: it has no `test.run` operation, so
-- `operation_id` is null for it and only for it; its life is that of a placed run without the one start per operation
-- (placed, accepted, running while the VM lives, ended when the target deleted it, refused, lost or cancelled).
--
-- A grant of a work start may now name another device than its caller for the kind `work` as well.
--
-- The previous hub code runs on this schema: it writes only the kind `run` into `hub.run_placement` (the default) with
-- an operation, and only the kinds `work` and `ci` with `target = caller` into `hub.work_start`, which the relaxed
-- checks still admit. Only metadata; the session's calls and its workspace pass between the devices as sealed records
-- on their sockets and are kept nowhere (rule E-67). No row is deleted (E-66): the history trigger of
-- `hub.run_placement` keeps every change of `state` and `target`.

ALTER TABLE hub.run_placement ADD COLUMN kind text NOT NULL DEFAULT 'run' CHECK (kind IN ('run','work'));
ALTER TABLE hub.run_placement ALTER COLUMN operation_id DROP NOT NULL;
ALTER TABLE hub.run_placement ADD CONSTRAINT run_placement_kind_operation
  CHECK ((kind = 'run') = (operation_id IS NOT NULL));

ALTER TABLE hub.work_start DROP CONSTRAINT work_start_check;
ALTER TABLE hub.work_start ADD CONSTRAINT work_start_check CHECK (
  target IS NULL OR (closed_at IS NULL AND (target = caller OR kind IN ('run','work')))
);
