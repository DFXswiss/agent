-- 0066_skill_sets: organization skill sets (ADR-433 section 5; 02-data-model.md section 2.6).
--
-- A session start whose organization skill source could not be used fails `skills_unavailable`; the runner's audit row
-- `session.skills` then notifies the admins of the organization with the new notification kind `skills.failed`
-- (`agent_hub.notifications.skills`). Additive: the previous hub code starts on this schema.

ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (
  'whiteboard.entry', 'task.idle', 'task.failed', 'task.attention', 'invite.accepted', 'rotation.required',
  'agent.account_change', 'org.admitted', 'operator.request', 'device.needed', 'model.switched',
  'prompt.waiting_for_device', 'support.release', 'support.access', 'support.people', 'subscription.attention', 'task.reply',
  'skills.failed'))
  NOT VALID;
