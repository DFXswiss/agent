-- 0050_person_requests: agreements with people run on the platform (ADR-113; 02-data-model.md sections 2.4 and 2.6).
--
-- A task captured for another person than its owner (status `todo`, no agent) waits for that person: its attention
-- record is `needs_decision/assigned` with the person as its reference (`ref_kind` `user`). Answers and follow-up
-- questions between owner and person are the notification kind `task.reply` (a task-level whiteboard entry, or the
-- close of the task). The records of such tasks derived before this migration (`done/idle`) are removed; the job
-- `attention.backfill` derives them again as a known state, without notifying anybody. Every change is additive: the
-- previous hub code starts on this schema (it derives `done/idle` again for such a task when it changes).

ALTER TABLE hub.task_attention DROP CONSTRAINT task_attention_ref_kind_check;
ALTER TABLE hub.task_attention ADD CONSTRAINT task_attention_ref_kind_check
  CHECK (ref_kind IN ('operation', 'session', 'user'));

ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (
  'whiteboard.entry', 'task.idle', 'task.failed', 'task.attention', 'invite.accepted', 'rotation.required',
  'agent.account_change', 'org.admitted', 'operator.request', 'device.needed', 'model.switched',
  'prompt.waiting_for_device', 'support.release', 'support.access', 'support.people', 'task.reply'))
  NOT VALID;

DELETE FROM hub.task_attention a USING hub.task t
  WHERE a.task_id = t.id AND t.status = 'todo' AND t.assignee_id <> t.owner_id AND t.state = 'idle'
  AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0);
