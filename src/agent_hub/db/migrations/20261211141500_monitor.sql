-- 20261211141500_monitor: the working mode monitor - its records at the hub (ADR-940 section 9, 02-data-model.md section 2.16)
-- requires: 0098_skill_sets
-- requires: 20261210092540_row_history
--
-- `monitor`: one row per task that had the mode `monitor` switched on, written the first time the hub needs it (a
-- person's read or write, the sweep). Plaintext only: the state and its reason, the interval and the brakes' bounds,
-- the times of the last run, the last success and the last hit, the version of the check, the cost base of the day.
-- Every change of a watched column is kept in `hub.row_history` (rule E-66, `agent_hub.storage.history`).
--
-- `monitor_check`: every version of a task's check script, sealed under the task's workgroup key by the guest
-- (ADR-940 section 2); the hub keeps the sealed bytes, their SHA-256 and size and never opens them. Append-only.
--
-- `monitor_run`: every run the hub ordered, with the device that ran it, the outcome, the counts and the sealed
-- result and state the device reported (the hub never opens them). The state moves once from `ordered` to an outcome.
--
-- `monitor_hit`: the hits by their digest (an HMAC of the check's key under the check's sealed salt): opened by a run,
-- cleared by a later successful run; a new opening of the same digest is a new row. Acknowledgement and mute are
-- columns of the open row.
--
-- `monitor_wake`: every wake the hub ordered for a task's session, with the run it names and when the device
-- delivered it.
--
-- `notification.kind` gains `monitor.alert` (ADR-940 section 7).
--
-- Every change is additive: the previous hub code starts on this schema and ignores the new tables.

CREATE TABLE hub.monitor (
  task_id                  uuid        PRIMARY KEY,
  org_id                   uuid        NOT NULL,
  wg_id                    uuid        NOT NULL,
  state                    text        NOT NULL CHECK (state IN ('running', 'degraded', 'stale', 'paused')),
  reason                   text        NULL CHECK (reason IN ('person', 'wake_cap', 'cost_cap', 'error', 'timeout')),
  interval_s               integer     NOT NULL CHECK (interval_s BETWEEN 60 AND 86400),
  wakes_per_hour           integer     NOT NULL CHECK (wakes_per_hour BETWEEN 1 AND 60),
  daily_cost_cap_micro_usd bigint      NOT NULL CHECK (daily_cost_cap_micro_usd BETWEEN 0 AND 1000000000000),
  check_version            integer     NULL CHECK (check_version >= 1),
  last_started_at          timestamptz NULL,
  last_ok_at               timestamptz NULL,
  last_hit_at              timestamptz NULL,
  last_error_code          text        NULL CHECK (last_error_code ~ '^[a-z][a-z0-9_]{{0,63}}$'),
  paused_by                uuid        NULL,
  cost_day                 date        NULL,
  cost_base_micro_usd      bigint      NULL CHECK (cost_base_micro_usd >= 0),
  state_at                 timestamptz NOT NULL,
  created_at               timestamptz NOT NULL,
  updated_at               timestamptz NOT NULL,
  CHECK ((state = 'paused') = (reason IN ('person', 'wake_cap', 'cost_cap'))),
  CHECK ((state = 'degraded') = (reason IN ('error', 'timeout'))),
  CHECK ((cost_day IS NULL) = (cost_base_micro_usd IS NULL))
);
CREATE INDEX monitor_wg ON hub.monitor (wg_id, updated_at DESC, task_id DESC);

CREATE TABLE hub.monitor_check (
  task_id        uuid        NOT NULL,
  version        integer     NOT NULL CHECK (version >= 1),
  sealed         bytea       NOT NULL CHECK (octet_length(sealed) BETWEEN 1 AND 393216),
  sha256         text        NOT NULL CHECK (sha256 ~ '^[0-9a-f]{{64}}$'),
  set_by_session uuid        NOT NULL,
  set_at         timestamptz NOT NULL,
  PRIMARY KEY (task_id, version)
);

CREATE TABLE hub.monitor_run (
  id            uuid        PRIMARY KEY,
  task_id       uuid        NOT NULL,
  session_id    uuid        NOT NULL,
  device_id     uuid        NOT NULL,
  check_version integer     NOT NULL CHECK (check_version >= 1),
  state         text        NOT NULL CHECK (state IN ('ordered', 'ok', 'error', 'timeout')),
  error_code    text        NULL CHECK (error_code ~ '^[a-z][a-z0-9_]{{0,63}}$'),
  timeout_s     integer     NOT NULL CHECK (timeout_s BETWEEN 30 AND 120),
  ordered_at    timestamptz NOT NULL,
  started_at    timestamptz NULL,
  ended_at      timestamptz NULL,
  reported_at   timestamptz NULL,
  operations    integer     NULL CHECK (operations BETWEEN 0 AND 10000),
  hits          integer     NULL CHECK (hits BETWEEN 0 AND 50),
  woke          boolean     NOT NULL DEFAULT false,
  result_sealed bytea       NULL CHECK (octet_length(result_sealed) <= 1048576),
  state_sealed  bytea       NULL CHECK (octet_length(state_sealed) <= 393216),
  CHECK ((state = 'ordered') = (reported_at IS NULL)),
  CHECK (state = 'error' OR state = 'timeout' OR error_code IS NULL)
);
CREATE INDEX monitor_run_task ON hub.monitor_run (task_id, ordered_at DESC, id DESC);
CREATE INDEX monitor_run_open ON hub.monitor_run (device_id, ordered_at) WHERE state = 'ordered';
CREATE INDEX monitor_run_ok ON hub.monitor_run (task_id, ended_at DESC) WHERE state = 'ok';

CREATE TABLE hub.monitor_hit (
  id           uuid        PRIMARY KEY,
  task_id      uuid        NOT NULL,
  digest       text        NOT NULL CHECK (digest ~ '^[A-Za-z0-9_-]{{43}}$'),
  fingerprint  text        NOT NULL CHECK (fingerprint ~ '^[A-Za-z0-9_-]{{43}}$'),
  severity     text        NOT NULL CHECK (severity IN ('info', 'warn', 'critical')),
  state        text        NOT NULL CHECK (state IN ('open', 'cleared')),
  opened_run   uuid        NOT NULL,
  changed_run  uuid        NULL,
  cleared_run  uuid        NULL,
  opened_at    timestamptz NOT NULL,
  changed_at   timestamptz NULL,
  cleared_at   timestamptz NULL,
  acked        boolean     NOT NULL DEFAULT false,
  muted_until  timestamptz NULL,
  CHECK ((state = 'cleared') = (cleared_at IS NOT NULL)),
  CHECK ((cleared_run IS NULL) = (cleared_at IS NULL))
);
CREATE UNIQUE INDEX monitor_hit_open ON hub.monitor_hit (task_id, digest) WHERE state = 'open';
CREATE INDEX monitor_hit_task ON hub.monitor_hit (task_id, opened_at DESC, id DESC);

CREATE TABLE hub.monitor_wake (
  id           uuid        PRIMARY KEY,
  task_id      uuid        NOT NULL,
  run_id       uuid        NULL,
  kind         text        NOT NULL CHECK (kind IN ('hits', 'degraded')),
  new_hits     integer     NOT NULL CHECK (new_hits >= 0),
  changed_hits integer     NOT NULL CHECK (changed_hits >= 0),
  cleared_hits integer     NOT NULL CHECK (cleared_hits >= 0),
  ordered_at   timestamptz NOT NULL,
  delivered_at timestamptz NULL,
  delivered_by uuid        NULL,
  CHECK ((delivered_at IS NULL) = (delivered_by IS NULL))
);
CREATE INDEX monitor_wake_task ON hub.monitor_wake (task_id, ordered_at DESC, id DESC);
CREATE INDEX monitor_wake_open ON hub.monitor_wake (task_id, ordered_at) WHERE delivered_at IS NULL;

REVOKE ALL ON hub.monitor, hub.monitor_check, hub.monitor_run, hub.monitor_hit, hub.monitor_wake FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.monitor, hub.monitor_run, hub.monitor_hit, hub.monitor_wake TO {writer};
GRANT SELECT, INSERT ON hub.monitor_check TO {writer};

CREATE TRIGGER monitor_history AFTER UPDATE OR DELETE ON hub.monitor
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'task_id', '', 'state,reason,interval_s,wakes_per_hour,daily_cost_cap_micro_usd,check_version,last_started_at,last_error_code,paused_by,cost_day,cost_base_micro_usd', '');
CREATE TRIGGER monitor_hit_history AFTER UPDATE OR DELETE ON hub.monitor_hit
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'id', '', 'fingerprint,severity,acked,muted_until', '');
CREATE TRIGGER monitor_check_append BEFORE UPDATE OR DELETE ON hub.monitor_check
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();

ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (
  'whiteboard.entry', 'task.idle', 'task.failed', 'task.attention', 'invite.accepted', 'rotation.required',
  'agent.account_change', 'org.admitted', 'operator.request', 'device.needed', 'model.switched',
  'prompt.waiting_for_device', 'support.release', 'support.access', 'support.people', 'subscription.attention', 'task.reply',
  'skills.failed', 'monitor.alert'))
  NOT VALID;
