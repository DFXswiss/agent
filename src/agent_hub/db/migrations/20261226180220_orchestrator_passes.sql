-- 20261226180220_orchestrator_passes: the passes of a user's hosted orchestrator: when the platform starts them, and the events of the watched tasks that wake it
-- requires: 20261226100731_orchestrator_claim_and_leads
--
-- `agent_hub.orchestration.passes` starts the passes of a user's hosted orchestrator without a prompt of the user. The
-- schedule lies here and never in a session, so a pause, a move, a release or a replaced session loses nothing.
-- - `orchestrator_passes`: one row per user. The open pass (`pass_id`, ordered and not handed to the session yet) with
--   the events it names, the last pass the session took, the user's pause, and the time before which no pass is ordered.
--   No row means that nothing was ordered or paused yet.
-- - `orchestrator_watch.event`: the newest event of a watched task no pass has named yet. A pass takes it along in the
--   transaction that orders it, so an event during a pass stays for the next one, and several of a task become one.
-- IDs, kinds and times only: no title, text or reason. Never deleted (rule E-66), old values in `hub.row_history`.
-- Additive: the previous hub code starts on this schema and ignores the table and the columns.

CREATE TABLE hub.orchestrator_passes (
  user_id      uuid        PRIMARY KEY,
  paused_at    timestamptz,
  not_before   timestamptz,
  pass_id      uuid,
  cause        text        CHECK (cause IN ('schedule', 'event')),
  ordered_at   timestamptz,
  event_tasks  uuid[],
  event_kinds  text[],
  led_tasks    uuid[],
  last_pass    uuid,
  last_cause   text        CHECK (last_cause IN ('schedule', 'event')),
  last_at      timestamptz,
  last_session uuid,
  CHECK (num_nonnulls(pass_id, cause, ordered_at, event_tasks, event_kinds, led_tasks) IN (0, 6)),
  CHECK (pass_id IS NULL OR cardinality(event_tasks) = cardinality(event_kinds)),
  CHECK (num_nonnulls(last_pass, last_cause, last_at, last_session) IN (0, 4))
);
-- the pass a device reports, and the repeat of a report
CREATE UNIQUE INDEX orchestrator_passes_open ON hub.orchestrator_passes (pass_id) WHERE pass_id IS NOT NULL;
CREATE UNIQUE INDEX orchestrator_passes_last ON hub.orchestrator_passes (last_pass) WHERE last_pass IS NOT NULL;

ALTER TABLE hub.orchestrator_watch
  ADD COLUMN event    text CHECK (event IN ('idle', 'question', 'failed', 'stopped')),
  ADD COLUMN event_at timestamptz,
  ADD CHECK ((event IS NULL) = (event_at IS NULL));
-- the users that watch a task
CREATE INDEX orchestrator_watch_task ON hub.orchestrator_watch (task_id, user_id) WHERE ended_at IS NULL;
-- a user's events no pass has named yet, the oldest first
CREATE INDEX orchestrator_watch_event ON hub.orchestrator_watch (user_id, event_at, task_id)
  WHERE ended_at IS NULL AND event_at IS NOT NULL;

CREATE TRIGGER orchestrator_passes_history AFTER UPDATE OR DELETE ON hub.orchestrator_passes
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id', '', '', '');

REVOKE ALL ON hub.orchestrator_passes FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.orchestrator_passes TO {writer};
