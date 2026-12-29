-- 20261229142415_owner_head_write_repairs: the branch counted in characters and the merge queue's requests of before the exemption's record asked again (ADR-695, Review 2 of #4172)
-- requires: 20261229120000_owner_head_writes
--
-- `hub.core_head_write.branch` counted bytes, the model of `written` (`agent_hub.outbox.bodies.WrittenHead`) counts
-- characters: a name of up to 255 characters outside ASCII passed the model and broke the insert after GitHub had taken
-- the write, so the rejected item rolled back the operation's end. The check counts characters now, as the model and
-- the contract do; every row kept so far has at most 255 bytes and so at most 255 characters. Checked without a long
-- lock first (`NOT VALID`), then validated.
--
-- `hub.merge_request.owner_exempt` came with the default false, also for a request that waited in GitHub's merge queue
-- when `20261229120000_owner_head_writes` was applied and that may rest on a merge owner's exemption no column recorded:
-- a later end of that person's authority then never took it out of the queue. Each such request still waiting takes
-- true, so its next look asks the authority again (`agent_hub.merging.executor._owner_gone`), and one the authority does
-- not hold leaves the queue once and is assessed again under the rules of everybody else (fail closed). A request
-- enqueued after that migration carries what its own assessment wrote and stays as it is.

ALTER TABLE hub.core_head_write DROP CONSTRAINT core_head_write_branch_check;
ALTER TABLE hub.core_head_write ADD CONSTRAINT core_head_write_branch_check
  CHECK (char_length(branch) BETWEEN 1 AND 255) NOT VALID;
ALTER TABLE hub.core_head_write VALIDATE CONSTRAINT core_head_write_branch_check;

UPDATE hub.merge_request SET owner_exempt = true
WHERE state = 'queued' AND enqueued_at IS NOT NULL AND NOT owner_exempt
  AND enqueued_at < (SELECT applied_at FROM hub.schema_version WHERE version = 20261229120000);
