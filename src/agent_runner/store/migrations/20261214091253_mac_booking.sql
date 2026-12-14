-- 20261214091253_mac_booking: A dedicated Mac held for a workgroup's booking and moved between its sessions (ADR-1106).
-- requires: 0052_dedicated_mac
--
-- A dedicated Mac of scope `workgroup` is the allocation of a box to a booking the hub decided (`booking_id`, ADR-1106):
-- it lives until the booking's end, never shorter than its minimum period (`minimum_until`), and is held by one session
-- of the workgroup at a time (`holder_session_id`, `holder_task_id`; both null while nobody holds it; `holder_seq` the
-- hub's number of the last assignment carried out, so an older order never moves the Mac back). `task_id` and
-- `requested_by` stay the task and session of the request that booked it. A move to another session of the workgroup
-- changes only the holder: the box keeps its account and files and is not erased. The partial unique indexes make "one
-- live allocation per booking" and "a session holds at most one booked Mac" database rules.
ALTER TABLE runner.mac DROP CONSTRAINT mac_scope_check;
ALTER TABLE runner.mac ADD CONSTRAINT mac_scope_check CHECK (scope IN ('task', 'session', 'workgroup'));
ALTER TABLE runner.mac
    ADD COLUMN booking_id uuid,
    ADD COLUMN minimum_until timestamptz,
    ADD COLUMN holder_session_id uuid,
    ADD COLUMN holder_task_id uuid,
    ADD COLUMN holder_seq integer NOT NULL DEFAULT 0 CHECK (holder_seq >= 0);
ALTER TABLE runner.mac ADD CONSTRAINT mac_booking_scope CHECK (
    (scope = 'workgroup') = (booking_id IS NOT NULL)
    AND (scope = 'workgroup') = (minimum_until IS NOT NULL)
    AND (holder_session_id IS NULL) = (holder_task_id IS NULL)
    AND (scope = 'workgroup' OR holder_session_id IS NULL)
);
CREATE UNIQUE INDEX mac_booking_live ON runner.mac (booking_id) WHERE scope = 'workgroup' AND state <> 'released';
CREATE UNIQUE INDEX mac_holder_live ON runner.mac (holder_session_id)
    WHERE scope = 'workgroup' AND state <> 'released' AND holder_session_id IS NOT NULL;
