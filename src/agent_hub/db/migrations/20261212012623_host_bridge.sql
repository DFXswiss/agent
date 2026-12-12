-- 20261212012623_host_bridge: The laptop bridge of ADR-904 stage S4a: the owner's switch, the releases to workgroups and the requests of host operations
-- requires: 20261211124936_auto_merge
--
-- The laptop bridge is a part of the owner's agent tool on the owner's own computer (ADR-904 section 4). It answers the
-- operations `host.exec` and `host.file` of the owner's own tasks; the hub decides every use (rule E-72 point 1B,
-- ADR-904 decisions 5 and 13) and keeps no content: the parameters stay in the sealed `operation.params` event, the
-- answer is the bridge's sealed envelope (04-crypto.md section 4.3 format, kind `host.answer`), which only the
-- workgroup's key holders open.
--
-- `host_bridge` is the owner's switch and presence: `enabled` as the agent tool set it last (`agent-platform host on|off`),
-- the agent that set it and `seen_at`, the last time that agent asked the hub for a request (a poll). The bridge is
-- connected while `enabled` is true and `seen_at` is at most `hostbridge.service.ONLINE` old.
--
-- `host_release` names the workgroups the owner released the bridge to: only workgroups of the owner's private
-- organization in which the owner is the only writer (ADR-904 decision 13, checked at the release and at every use).
-- Switching off keeps the row (rule E-66).
--
-- `host_request` is one row per attempt of a host operation the hub admitted: who and where (task, session, device,
-- owner), the state (`waiting` for the bridge, `taken` by it, `answered`, `failed`), the outcome (an operation error
-- code or `ok`), the times and the sealed answer (`sealed`). A request is never queued for later: one the bridge does not take by
-- `take_by` (a few seconds, or the session's `wait_seconds` of at most 300) fails `host_offline`, one it does not
-- answer in time `timeout` (ADR-904 section 4).
--
-- The hub deletes none of these rows. Every change is additive: the previous hub code starts on this schema and
-- ignores the new tables.

CREATE TABLE hub.host_bridge (
  user_id     uuid        PRIMARY KEY,
  agent_id    uuid        NOT NULL,
  enabled     boolean     NOT NULL,
  switched_at timestamptz NOT NULL,
  seen_at     timestamptz NULL
);

CREATE TABLE hub.host_release (
  user_id uuid        NOT NULL,
  wg_id   uuid        NOT NULL,
  org_id  uuid        NOT NULL,
  enabled boolean     NOT NULL,
  set_at  timestamptz NOT NULL,
  PRIMARY KEY (user_id, wg_id)
);
CREATE INDEX host_release_wg ON hub.host_release (wg_id);

CREATE TABLE hub.host_request (
  operation_id uuid        NOT NULL,
  attempt      integer     NOT NULL CHECK (attempt BETWEEN 1 AND 4),
  type         text        NOT NULL CHECK (type IN ('host.exec', 'host.file')),
  org_id       uuid        NOT NULL,
  wg_id        uuid        NOT NULL,
  task_id      uuid        NOT NULL,
  session_id   uuid        NOT NULL,
  device_id    uuid        NOT NULL,
  owner_id     uuid        NOT NULL,
  agent_id     uuid        NULL,
  state        text        NOT NULL CHECK (state IN ('waiting', 'taken', 'answered', 'failed')),
  outcome      text        NULL CHECK (outcome ~ '^[a-z_]+$' AND char_length(outcome) <= 40),
  sealed       jsonb       NULL CHECK (sealed IS NULL OR jsonb_typeof(sealed) = 'object'),
  created_at   timestamptz NOT NULL,
  take_by      timestamptz NOT NULL CHECK (take_by > created_at),
  taken_at     timestamptz NULL,
  finished_at  timestamptz NULL,
  PRIMARY KEY (operation_id, attempt),
  CHECK ((outcome IS NULL) = (finished_at IS NULL)),
  CHECK ((state IN ('answered', 'failed')) = (finished_at IS NOT NULL)),
  CHECK (sealed IS NULL OR outcome = 'ok')
);
CREATE INDEX host_request_owner_open ON hub.host_request (owner_id, created_at) WHERE finished_at IS NULL;
CREATE INDEX host_request_task ON hub.host_request (task_id, created_at DESC);

-- rule E-66: a switch and a release overwrite their row; `hub.keep_row()` keeps what they overwrote (the bridge's
-- last poll, `seen_at`, is no change worth a row). A request moves forward once per state and keeps its row.
CREATE TRIGGER host_bridge_history AFTER UPDATE OR DELETE ON hub.host_bridge
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id', '', 'agent_id,enabled,switched_at', '');
CREATE TRIGGER host_release_history AFTER UPDATE OR DELETE ON hub.host_release
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'user_id,wg_id', '', '', '');

REVOKE ALL ON hub.host_bridge, hub.host_release, hub.host_request FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.host_bridge TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.host_release TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.host_request TO {writer};
