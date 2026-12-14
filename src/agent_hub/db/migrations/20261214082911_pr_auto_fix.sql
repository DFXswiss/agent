-- 20261214082911_pr_auto_fix: auto-fix of conflicts: setting, orders, retries
-- requires: 20261212151132_pr_watch_bound
--
-- ADR-1088 (02-data-model.md section 2.4, 03-api.md section 6.1, `agent_hub.autofix`): behind the feature switch
-- `auto_fix_conflicts` the hub orders the fix of a confirmed merge conflict of a linked pull request as priority 1.
--
-- `hub.pr_link_auto_fix`: a person's setting of auto-fix per link (`on` or `off`; a link without a row is `on`), who
-- set it and when. Updated in place, never deleted by the hub (E-66); a link's row goes with the link.
--
-- `hub.pr_link_fix`: the hub's orders to fix a conflict and the conflicts it could not order, one row per occasion.
-- `task_id` is the responsible task (for `no_task` the link's own task, whose assignee or owner is told), `conflict_key`
-- the opaque key of the conflict the report named (pull request, head and base), `head_key` the opaque key of the head
-- alone (null when the device could not read it), `state` the order's state (`ordered`, `handed`, `taken`, `outdated`,
-- `superseded`, `lost`) or `blocked` with its `reason`, `priority` the order's priority (1, the only one today),
-- `session_id` the session it was handed to, `started_session_id` the session the hub started for it (at most one per
-- link and head), `sealed_step` the step that unblocks a blocked row, sealed by the device under the workgroup key
-- (04-crypto.md section 4.11b, label `pr-fix-step`), and the times it was ordered, handed, taken and ended, the time the
-- pull request was read clean after it (`cleared_at`: the same conflict may be ordered again) and the time a person was
-- told of a blocked row (`notified_at`, once per link, head and reason). The hub deletes no row (E-66): an order ends by
-- its state. Only IDs, opaque keys, codes, times and the sealed step: nothing of the pull request in clear.
--
-- `hub.pr_link_watch_hint`: when the hub last sent a device the content-free hint `pr_watch_now` after a push to a base
-- (at most one per device every 30 seconds, `autofix.store.HINT_GAP_S`). Overwritten by the next hint.
--
-- `hub.pr_link_watch.pending_reads`: the reports in a row that read the link `checking` with reason `pending` while
-- auto-fix was in effect (the hub orders an early read after the first three); `recheck_at`: the time a client's fresh
-- read found a conflict the kept state does not show, which sets the link first in the next assignment.
--
-- `notification_kind_check` admits `pr.conflict_unfixable`; as `20261211180947_work_watchers` it reads the kinds the
-- check admits in the database it runs on and adds its own, so a kind another migration admitted stays. NOT VALID as
-- before.
--
-- Additive: the previous hub code names none of the new tables and writes `hub.pr_link_watch` with its own columns,
-- so a row it inserts takes the defaults of the new ones.

CREATE TABLE hub.pr_link_auto_fix (
  wg_id   uuid        NOT NULL,
  epoch   integer     NOT NULL,
  tag     text        NOT NULL,
  setting text        NOT NULL CHECK (setting IN ('on', 'off')),
  set_by  uuid        NOT NULL,
  set_at  timestamptz NOT NULL,
  PRIMARY KEY (wg_id, epoch, tag),
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE
);

CREATE TABLE hub.pr_link_fix (
  id                 uuid        PRIMARY KEY,
  wg_id              uuid        NOT NULL,
  epoch              integer     NOT NULL,
  tag                text        NOT NULL,
  task_id            uuid        NOT NULL,
  conflict_key       text        NOT NULL CHECK (length(conflict_key) = 43
                                   AND conflict_key ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  head_key           text        NULL CHECK (length(head_key) = 43 AND head_key ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  state              text        NOT NULL CHECK (state IN ('ordered', 'handed', 'taken', 'outdated', 'superseded',
                                   'lost', 'blocked')),
  reason             text        NULL CHECK (reason IN ('fork_unwritable', 'branch_protected', 'repo_not_allowed',
                                   'identity', 'not_connected', 'no_task', 'wake_failed')),
  priority           integer     NOT NULL DEFAULT 1 CHECK (priority = 1),
  session_id         uuid        NULL,
  started_session_id uuid        NULL,
  sealed_step        text        NULL CHECK (length(sealed_step) BETWEEN 1 AND 4000
                                   AND sealed_step ~ '^[A-Za-z0-9_-]*$'),
  ordered_at         timestamptz NOT NULL,
  handed_at          timestamptz NULL,
  taken_at           timestamptz NULL,
  ended_at           timestamptz NULL,
  cleared_at         timestamptz NULL,
  notified_at        timestamptz NULL,
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE,
  CONSTRAINT pr_link_fix_blocked CHECK ((state = 'blocked') = (reason IS NOT NULL)),
  CONSTRAINT pr_link_fix_step CHECK (sealed_step IS NULL OR state = 'blocked')
);
CREATE INDEX pr_link_fix_link ON hub.pr_link_fix (wg_id, epoch, tag, ordered_at DESC);
CREATE INDEX pr_link_fix_open ON hub.pr_link_fix (ordered_at)
  WHERE state IN ('ordered', 'handed') OR (state = 'blocked' AND notified_at IS NULL);
CREATE INDEX pr_link_fix_task ON hub.pr_link_fix (task_id);

CREATE TABLE hub.pr_link_watch_hint (
  device_id  uuid        PRIMARY KEY,
  hinted_at  timestamptz NOT NULL
);

ALTER TABLE hub.pr_link_watch
  ADD COLUMN pending_reads integer NOT NULL DEFAULT 0 CHECK (pending_reads BETWEEN 0 AND 1000000),
  ADD COLUMN recheck_at timestamptz NULL;

CREATE TRIGGER pr_link_auto_fix_history AFTER UPDATE OR DELETE ON hub.pr_link_auto_fix
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', '', '');
CREATE TRIGGER pr_link_fix_history AFTER UPDATE OR DELETE ON hub.pr_link_fix
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '');

REVOKE ALL ON hub.pr_link_auto_fix, hub.pr_link_fix, hub.pr_link_watch_hint FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_auto_fix, hub.pr_link_fix, hub.pr_link_watch_hint TO {writer};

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
