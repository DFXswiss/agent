-- 20261227063500_open_steps_need_and_age: What the agent on an open step waits for, and the age of the open steps (ADR-2911 decision 5)
-- requires: 20261227041200_open_steps_at_work
--
-- `hub.task_attention.need`: while an agent works on an open step, its record keeps naming the person of the step. When
-- that agent waits for credit, a computer or a choice about model quota, the record names that reason here as well, so
-- the hub tells the people who can help once per occasion. NULL for every other record.
--
-- The records that 20261226140000_open_steps and 20261227041200_open_steps_at_work removed were derived again with the
-- last state change of their task as `since`, so an old step stood behind newer ones. A step waits since it was
-- captured: every open one gets that time. `updated_at` grows, so a client takes the record. `hub.task_attention` is a
-- projection. Additive: the previous hub code names its columns and runs on this schema.

ALTER TABLE hub.task_attention ADD COLUMN need text NULL;

UPDATE hub.task_attention a
  SET since = t.created_at, updated_at = GREATEST(now(), a.updated_at + interval '1 microsecond')
  FROM hub.task t, hub.operation o
  WHERE a.task_id = t.id AND o.id = t.request_operation_id AND o.type = 'person.request'
  AND a.reason = 'assigned' AND a.since <> t.created_at;
