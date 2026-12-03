-- The model access a session last ran on, as `model.access` names it (05-runner.md section 10.1, ADR-081 section 5).
--
-- `model_access` reports the organization's subscriptions (the operator's pool) as `subscription`, like the owner's
-- own subscription; which of the two it was could only be read from `runner.operator_binding`, which the renewal drops
-- for every session that is not live (suspended) and which a daemon whose pool is made of shared subscriptions does
-- not see before its first resolution after a restart. A resume then took a session of the pool for one on the
-- owner's own subscription and reported a switch it never made. Every resolution writes both columns; they survive a
-- pause, a restart and the loss of the binding. NULL `model_label` (a session resolved before these columns) means
-- unknown.
--
-- `model_label`: the access the resolution chose. `model_key`: the access key of that access that can run out
-- (`model.limits`: `own:<owner>`, `operator:<entry>`, `dfxkey:<device>`), NULL when it cannot run out; the next
-- resolution checks its limit, so a move away from a used-up pool entry is reported as `exhausted` after a pause too.
ALTER TABLE runner.session
    ADD COLUMN model_label text CHECK (model_label IN ('subscription', 'api_key', 'operator', 'platform')),
    ADD COLUMN model_key text;
