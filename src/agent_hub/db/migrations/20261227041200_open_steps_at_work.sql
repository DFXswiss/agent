-- 20261227041200_open_steps_at_work: The renewed records of the open steps an agent works on, waits or failed at (ADR-2911 decision 5)
-- requires: 20261226140000_open_steps
--
-- An open step waits for its person until its task is closed, also while an agent works on it. The records of the open
-- captured requests that were derived before and name another situation are removed; the job `attention.backfill`
-- derives them again as a known state, without notifying anybody, as after 20261226140000_open_steps.
-- `hub.task_attention` is a projection: the task itself keeps everything. Additive: the previous hub code starts on
-- this schema.

DELETE FROM hub.task_attention a USING hub.task t, hub.operation o
  WHERE a.task_id = t.id AND o.id = t.request_operation_id AND o.type = 'person.request'
  AND t.state <> 'closed' AND a.reason <> 'assigned';
