-- 20261231081500_model_wake: the hub's own continuations of a main session the model provider refused (ADR-4686)
--
-- The runner continues a turn the provider refused by the hub's schedule. What no runner continues any more - it gave
-- the turn up, lost its note of it, or the provider refused the login of the access - the hub continues itself
-- (`agent_hub.sessions.model_wake`). `model_wake` is append-only, one row per step:
--
-- - `planned`: the hub continues the session at `due_at` after the stop `stop_seq` (the session's `idle` transition with
--   the reason `reason`), as the continuation number `attempt` of a chain of refusals that began at `first_at`
--   (`wake_id` = `id`);
-- - `delivered`: the device `device_id` handed the continuation `wake_id` to the session;
-- - `exhausted`: the chain lasted as long as the platform goes on (`agent_hub.models.refusals.BOUNDS`): a person has to
--   look at it (`wake_id` = `id`).
--
-- A stop is planned or given up once and a continuation is delivered at most once, also with two writers at once; the
-- hub deletes nothing (E-66).

CREATE TABLE hub.model_wake (
  id          uuid        PRIMARY KEY,
  wake_id     uuid        NOT NULL,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  task_id     uuid        NOT NULL,
  session_id  uuid        NOT NULL,
  stop_seq    integer     NOT NULL CHECK (stop_seq >= 1),
  event       text        NOT NULL CHECK (event IN ('planned', 'delivered', 'exhausted')),
  reason      text        NOT NULL CHECK (reason ~ '^model_[a-z_]{{1,57}}$'),
  attempt     integer     CHECK (attempt >= 1),
  first_at    timestamptz,
  due_at      timestamptz,
  device_id   uuid,
  at          timestamptz NOT NULL,
  CHECK ((event = 'delivered') = (wake_id <> id)),
  CHECK ((event = 'delivered') = (device_id IS NOT NULL)),
  CHECK ((event = 'delivered') = (attempt IS NULL AND first_at IS NULL)),
  CHECK ((event = 'planned') = (due_at IS NOT NULL))
);
-- one decision per stop of a session and one delivery per continuation
CREATE UNIQUE INDEX model_wake_stop ON hub.model_wake (session_id, stop_seq) WHERE event IN ('planned', 'exhausted');
CREATE UNIQUE INDEX model_wake_delivered ON hub.model_wake (wake_id) WHERE event = 'delivered';
-- the continuations that are due now
CREATE INDEX model_wake_due ON hub.model_wake (due_at) WHERE event = 'planned';

REVOKE ALL ON hub.model_wake FROM PUBLIC;
GRANT SELECT, INSERT ON hub.model_wake TO {writer};

CREATE TRIGGER model_wake_no_change BEFORE UPDATE OR DELETE ON hub.model_wake
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER model_wake_no_truncate BEFORE TRUNCATE ON hub.model_wake
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.model_wake ENABLE ALWAYS TRIGGER model_wake_no_change;
ALTER TABLE hub.model_wake ENABLE ALWAYS TRIGGER model_wake_no_truncate;
