-- 20261226140000_open_steps: The index of a person's open steps across organizations and the renewed records of the open requests (ADR-2911)
-- requires: 0054_person_requests
--
-- A session asks no question; what only a person can do is a task it captured with `person.request`. The attention
-- record of such a task is `needs_decision/assigned` with the person as its reference until the task is closed, also
-- when the person owns the asking task or has begun the step. `GET /v1/me/open-steps` reads a person's records across
-- every organization: the partial index holds exactly the records that wait for a named person, by that person.
--
-- The records of captured requests that are still open and were derived before (`done/unstarted` once the person had
-- begun) are removed; the job `attention.backfill` derives them again as a known state, without notifying anybody, as
-- after 0054_person_requests. `hub.task_attention` is a projection: the task itself keeps everything. Additive: the
-- previous hub code starts on this schema.

CREATE INDEX task_attention_step ON hub.task_attention (ref_id, since, task_id) WHERE reason = 'assigned';

DELETE FROM hub.task_attention a USING hub.task t, hub.operation o
  WHERE a.task_id = t.id AND o.id = t.request_operation_id AND o.type = 'person.request'
  AND t.state = 'idle' AND a.reason <> 'assigned';
