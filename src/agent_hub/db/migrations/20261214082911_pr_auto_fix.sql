-- 20261214082911_pr_auto_fix: auto-fix of conflicts: setting, orders, decided versions
-- requires: 20261212095639_row_history_bumps
-- requires: 20261211180947_work_watchers
--
-- ADR-1088 (02-data-model.md section 2.4.2, 03-api.md sections 4.6 and 6.1, `agent_hub.autofix`): behind the feature
-- switch `auto_fix_conflicts` the hub orders the fix of a conflict of a pull request of a core repository as priority
-- 1, reading the conflict from its own central pull request state (ADR-1137). `pull_id` is the ID of a pull request of
-- ADR-1137's `hub.core_pull` (migration `20261214110324_core_pulls`), named without a foreign key like every ID of
-- another area, so this migration depends on none of its tables and requires none of its migrations. It requires
-- `20261212095639_row_history_bumps` for the bump column of `hub.keep_row()` and `20261211180947_work_watchers`, whose
-- rewrite of `notification_kind_check` must run before this one adds its kind.
--
-- Every table carries the pull request's `org_id` (I-1 of ADR-1088), its export scope and row history.
--
-- `hub.pr_fix_setting`: a person's setting of auto-fix per pull request (`on` or `off`; a pull request without a row is
-- `on`), who set it and when. Updated in place, never deleted (E-66).
--
-- `hub.pr_fix`: the hub's orders to fix a conflict and the conflicts it could not order, one row per occasion. `task_id`
-- is the responsible task (for `no_task` the task of the pull request's newest `created` link, else of its newest
-- `pushed`, `rebased` or `resolved_conflicts` link, else null: told to nobody), `head_sha`/`base_sha`/`base_ref`
-- the commits and branch of the central state's consistent row it was decided on, `state` the order's state (`ordered`,
-- `handed`, `taken`, `outdated`, `superseded`, `lost`) or `blocked` with its `reason`, `priority` 1, `text` the
-- instruction the hub built (ADR-1088 section 5, in the clear like the state it is made of), `session_id` the session
-- it was handed to, `started_session_id` the session the hub started for it (at most one per pull request and head),
-- `error_code` the refusal of the session's operation or the guest, and the times; `checked_at` the newest time the sweep
-- looked at the order (it takes the one looked at longest ago first; a bump, no row version), `settled_at` the time a
-- taken order's turn was found ended without a refusal (not read again). `pr_fix_once` makes "never twice for the
-- same pull request, head and base until a clean read" a fact of the database: two concurrent decisions make one order;
-- an order that ends before it was handed was never sent and is cleared with its end (`cleared_at`), so it holds no key.
-- The hub deletes no row (E-66): an order ends by its state.
--
-- `hub.pr_fix_state`: per pull request the newest `version` of the central state's row the hub decided on (its
-- `read_at` in microseconds) and the time of that decision (`decided_at`, the sweep's order), and the
-- lock row every writer of `hub.pr_fix` takes first, after the pull request's advisory lock (ADR-1088 section 4).
--
-- `notification_kind_check` admits `pr.conflict_unfixable`; as `20261211180947_work_watchers` it reads the kinds the
-- check admits in the database it runs on and adds its own, so a kind another migration admitted stays. NOT VALID as
-- before.

CREATE TABLE hub.pr_fix_setting (
  pull_id uuid        PRIMARY KEY,
  org_id  uuid        NOT NULL,
  setting text        NOT NULL CHECK (setting IN ('on', 'off')),
  set_by  uuid        NOT NULL,
  set_at  timestamptz NOT NULL
);

CREATE TABLE hub.pr_fix (
  id                 uuid        PRIMARY KEY,
  pull_id            uuid        NOT NULL,
  org_id             uuid        NOT NULL,
  task_id            uuid        NULL,
  head_sha           text        NOT NULL CHECK (head_sha ~ '^[0-9a-f]{{40}}$'),
  base_sha           text        NOT NULL CHECK (base_sha ~ '^[0-9a-f]{{40}}$'),
  base_ref           text        NOT NULL CHECK (length(base_ref) BETWEEN 1 AND 255),
  state              text        NOT NULL CHECK (state IN ('ordered', 'handed', 'taken', 'outdated', 'superseded',
                                   'lost', 'blocked')),
  reason             text        NULL CHECK (reason IN ('fork_unwritable', 'branch_protected', 'repo_not_allowed',
                                   'identity', 'not_connected', 'merge_unsupported', 'no_task', 'wake_failed',
                                   'undelivered')),
  priority           integer     NOT NULL DEFAULT 1 CHECK (priority = 1),
  text               text        NULL CHECK (length(text) BETWEEN 1 AND 8000),
  session_id         uuid        NULL,
  started_session_id uuid        NULL,
  error_code         text        NULL CHECK (error_code ~ '^[a-z][a-z0-9_]{{0,63}}$'),
  ordered_at         timestamptz NOT NULL,
  handed_at          timestamptz NULL,
  taken_at           timestamptz NULL,
  ended_at           timestamptz NULL,
  cleared_at         timestamptz NULL,
  notified_at        timestamptz NULL,
  checked_at         timestamptz NULL,
  settled_at         timestamptz NULL,
  CONSTRAINT pr_fix_reason CHECK ((state = 'blocked' AND reason IS NOT NULL AND reason <> 'undelivered')
    OR (state = 'lost' AND (reason IS NULL OR reason = 'undelivered'))
    OR (state NOT IN ('blocked', 'lost') AND reason IS NULL)),
  CONSTRAINT pr_fix_task CHECK (task_id IS NOT NULL OR (state = 'blocked' AND reason = 'no_task'))
);
CREATE UNIQUE INDEX pr_fix_once ON hub.pr_fix (pull_id, head_sha, base_sha)
  WHERE cleared_at IS NULL AND state <> 'blocked';
CREATE INDEX pr_fix_pull ON hub.pr_fix (pull_id, ordered_at DESC);
CREATE INDEX pr_fix_open ON hub.pr_fix (ordered_at) WHERE state IN ('ordered', 'handed', 'taken');
CREATE INDEX pr_fix_task ON hub.pr_fix (task_id);
-- the orders of a task that may still be fixing (`agent_hub.autofix.store.fixing`, the device's pr-watch read): open, or
-- taken and not settled; a settled order's turn has ended, so the read skips it by this index (ADR-1191)
CREATE INDEX pr_fix_task_unsettled ON hub.pr_fix (task_id)
  WHERE state IN ('ordered', 'handed', 'taken') AND settled_at IS NULL;
CREATE INDEX pr_fix_session ON hub.pr_fix (session_id) WHERE state IN ('ordered', 'handed');

CREATE TABLE hub.pr_fix_state (
  pull_id    uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  version    bigint      NOT NULL CHECK (version >= 0),
  decided_at timestamptz NOT NULL
);

CREATE TRIGGER pr_fix_setting_history AFTER UPDATE OR DELETE ON hub.pr_fix_setting
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'pull_id', '', '', '');
CREATE TRIGGER pr_fix_history AFTER UPDATE OR DELETE ON hub.pr_fix
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'checked_at');

REVOKE ALL ON hub.pr_fix_setting, hub.pr_fix, hub.pr_fix_state FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_fix_setting, hub.pr_fix, hub.pr_fix_state TO {writer};

DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT 'pr.conflict_unfixable'
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
