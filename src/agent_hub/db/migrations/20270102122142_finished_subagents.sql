-- 20270102122142_finished_subagents: what the end of the finished subagents reads (ADR-4700 amendment, ADR-1191)
-- transaction: none
-- requires: 20270101031700_session_ping_subagent
--
-- The job `sessions.end_finished` judges the subagents an event names, and as a safety net walks through the resting
-- ones, and ends those whose job is done (`agent_hub.sessions.finished`). Each of its questions is one probe of an
-- index that holds only the rows it asks for:
--
-- - `session_child_rested`: the resting subagents alone, by their ID, which the walk reads in passes;
-- - `operation_instruct`: the instructions a session gave its subagents, so the question whether one is open or ended a
--   moment ago reads those alone and never the other operations of that session;
-- - `operation_session_finished`: the ended operations of a session by their end, so the question whether one ended a
--   moment ago reads none of the older ones;
-- - `workvm_assignment_in_use`: the work VMs of a session in which a job runs now and its browsers, as the devices that
--   hold them sample them;
-- - `audit_terminal_connect` and `audit_terminal_close`: the two rows the hub writes for a person's terminal tunnel, by
--   the session the tunnel attaches and by the request it belongs to, so the question whether a terminal is open at a
--   subagent reads these rows alone and never the audit log.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block.
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time, and a
-- rerun after an interruption runs every statement again, so the drop in front of an index removes only an invalid or
-- complete index of this file, never a row (KONZEPT E-66). Additive: the previous hub code neither reads nor needs
-- them.

DROP INDEX CONCURRENTLY IF EXISTS hub.session_child_rested;
CREATE INDEX CONCURRENTLY session_child_rested ON hub.session (id)
  WHERE depth > 0 AND state IN ('idle', 'suspended');
DROP INDEX CONCURRENTLY IF EXISTS hub.operation_instruct;
CREATE INDEX CONCURRENTLY operation_instruct ON hub.operation (session_id)
  INCLUDE (state, finished_at) WHERE type = 'subagent.instruct';
DROP INDEX CONCURRENTLY IF EXISTS hub.operation_session_finished;
CREATE INDEX CONCURRENTLY operation_session_finished ON hub.operation (session_id, finished_at)
  WHERE finished_at IS NOT NULL;
DROP INDEX CONCURRENTLY IF EXISTS hub.workvm_assignment_in_use;
CREATE INDEX CONCURRENTLY workvm_assignment_in_use ON hub.workvm_assignment (session_id)
  WHERE executing OR role = 'browser';
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_terminal_connect;
CREATE INDEX CONCURRENTLY audit_terminal_connect ON hub.audit ((detail ->> 'session_id'), at)
  WHERE action = 'terminal.connect';
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_terminal_close;
CREATE INDEX CONCURRENTLY audit_terminal_close ON hub.audit (target_id, seq)
  WHERE action = 'terminal.close';
