-- 20261228101500_workvm_disk_proof: the row of a placed work VM says why its disk may go (ML-18)
-- requires: 20261228081500_workvm_kept_until
--
-- The disk of a placement goes only with a stored proof (`agent_runner.workvm.manager.WorkVms._disk_goes`). One is the
-- time in `kept_until`. The others stand in `disk_proof`: no `started` was sent for the VM (`unstarted`), the hub ended
-- the placement (`ended`), or the instance is confirmed gone (`gone`). NULL: none of them, so the disk stays.
--
-- `started_attempt` is the newest attempt whose `started` was sent, '' for the first start: a time the hub names for
-- the disk counts only when it belongs to that attempt's stop or a later one (`agent_runner.workvm.records.named`).
--
-- No other column can say this: `kept_until` is empty both for a start without an answer and for a placement that
-- ended, and `remote_resumed_at` belongs to the row of the session's device.
--
-- Additive: NULL in every existing row, no rewrite of the table; such a disk goes by `kept_until` or the hub's word.
ALTER TABLE runner.workvm ADD COLUMN disk_proof text;
ALTER TABLE runner.workvm ADD COLUMN started_attempt text;
ALTER TABLE runner.workvm
    ADD CONSTRAINT workvm_disk_proof_check
    CHECK (disk_proof IS NULL OR (placement IS NOT NULL AND disk_proof IN ('unstarted', 'ended', 'gone')));
ALTER TABLE runner.workvm
    ADD CONSTRAINT workvm_started_attempt_check CHECK (started_attempt IS NULL OR placement IS NOT NULL);
