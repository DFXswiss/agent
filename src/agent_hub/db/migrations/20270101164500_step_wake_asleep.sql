-- 20270101164500_step_wake_asleep: the wakes an earlier hub dropped or wrongly gave up are due again (ADR-4685)
--
-- requires: 20270101012500_step_wake_ends
--
-- A hub of before `20270101012500_step_wake_ends` took any turn it heard of for the proof that the session was told. Such
-- a wake has neither an acknowledgement nor a time it is due (`delivered_at` and `next_at` NULL): the job passes it by,
-- the next main session does not take it over, and one without an attempt is not listed to the device either. The task
-- sleeps on. And a wake given up although a turn of the platform began after it was written was maybe taken: the job
-- `notifications.wake_steps` decides it anew by the turn and the reads of the session.
--
-- - The first statement makes the dropped wakes of the newest main session of an open task due, without an attempt, when
--   that session began no turn since by the clock of the hub and of its device. A session that worked since is not
--   disturbed for an old step.
-- - The second one makes such given-up wakes due with the attempts they had.
--
-- They are due 15 minutes after the migration, so a hub process of the version before, which may still run meanwhile,
-- does not handle them. The job takes at most ten per pass, drops those of a task whose working mode wakes it, and keeps
-- those of an ended session for the next one. No column, no lock beyond the rows, and the previous hub code runs on.

UPDATE hub.session_ping p SET attempts = 0, next_at = now() + interval '15 minutes'
  FROM hub.session s JOIN hub.task t ON t.id = s.task_id
  WHERE s.id = p.session_id AND s.depth = 0 AND t.state <> 'closed'
    AND p.kind IN ('operation.finished', 'subagent.finished') AND p.delivered_at IS NULL AND p.next_at IS NULL
    AND NOT EXISTS (SELECT 1 FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0
      AND (n.created_at, n.id) > (s.created_at, s.id))
    AND NOT EXISTS (SELECT 1 FROM hub.session_transition w WHERE w.session_id = s.id AND w.state = 'working'
      AND w.received_at >= p.created_at AND w.at >= p.created_at);

UPDATE hub.session_ping p SET gave_up_at = NULL, gave_up_reason = NULL, next_at = now() + interval '15 minutes'
  FROM hub.session s JOIN hub.task t ON t.id = s.task_id
  WHERE s.id = p.session_id AND s.depth = 0 AND t.state <> 'closed'
    AND p.gave_up_at IS NOT NULL AND p.delivered_at IS NULL
    AND NOT EXISTS (SELECT 1 FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0
      AND (n.created_at, n.id) > (s.created_at, s.id))
    AND EXISTS (SELECT 1 FROM hub.session_transition w WHERE w.session_id = s.id AND w.state = 'working'
      AND w.reason = 'platform_prompt' AND w.received_at > p.created_at AND w.at >= p.created_at);
