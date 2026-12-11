-- 20261211124936_auto_merge: auto-merge per task and per pull request: the workgroup switch, the setting of a link and the hub's decision state (ADR-695 section 10)
-- requires: 20261210092540_row_history
--
-- The hub decides auto-merge (ADR-820); the device that watches a linked pull request (ADR-608) reads its facts and
-- carries out the merge the hub orders (02-data-model.md section 2.4, 03-api.md sections 4.5 and 6.1).
--
-- `auto_merge_release` is the workgroup switch: `enabled` and the merge account of the organization (`identity_id`, a
-- company GitHub record, ADR-681), set by an admin of the organization. Nothing merges without a row with `enabled`
-- true and a merge account: no row exists by default, and switching it off keeps the row (rule E-66).
--
-- `pr_link_auto_merge` is the setting of one pull-request link (`on`, `off`, `inherit` - the task's working mode
-- `auto_merge` decides) with the extra conditions of decision D1 (`conditions`: `github_approvals`, `checks`,
-- `quiet_minutes`), set by a person with `wg:write`. A link without a row is `inherit` without extra conditions.
--
-- `auto_merge_state` is the hub's decision on the facts the watching device reported: `waiting` with the first missing
-- condition (`reason`), `merging` while an ordered `attempt` has no outcome yet, `merged`, or `stopped` after three
-- refusals of one head. `head_key` is the opaque key of the head the hub decided on last, `facts_key` the opaque key of
-- the facts of the newest ordered attempt (cleared when that attempt was outdated, so the same facts may be ordered
-- again), `refusals` the refused attempts of `head_key`. The keys are those of the device (04-crypto.md section 4.11),
-- never a SHA or a name. A row is updated only when one of its values changes; every update keeps the old values in
-- `hub.row_history`.
--
-- The hub deletes none of these rows; the rows of a link go with the link (`pr unlink`), like its watch rows. Every
-- change is additive: the previous hub code starts on this schema and ignores the new tables.

CREATE TABLE hub.auto_merge_release (
  wg_id       uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  enabled     boolean     NOT NULL,
  identity_id uuid        NULL,
  set_by      uuid        NOT NULL,
  set_at      timestamptz NOT NULL
);
CREATE INDEX auto_merge_release_org ON hub.auto_merge_release (org_id);

CREATE TABLE hub.pr_link_auto_merge (
  wg_id      uuid        NOT NULL,
  epoch      integer     NOT NULL,
  tag        text        NOT NULL,
  setting    text        NOT NULL CHECK (setting IN ('on', 'off', 'inherit')),
  conditions jsonb       NOT NULL CHECK (jsonb_typeof(conditions) = 'object'),
  set_by     uuid        NOT NULL,
  set_at     timestamptz NOT NULL,
  PRIMARY KEY (wg_id, epoch, tag),
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE
);

CREATE TABLE hub.auto_merge_state (
  wg_id      uuid        NOT NULL,
  epoch      integer     NOT NULL,
  tag        text        NOT NULL,
  state      text        NOT NULL CHECK (state IN ('waiting', 'merging', 'merged', 'stopped')),
  reason     text        NULL CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'closed', 'draft', 'fork',
                           'release_base', 'base_not_allowed', 'draft_hold', 'guard', 'review2', 'checks',
                           'migrations', 'not_mergeable', 'changes_requested', 'merge_criteria', 'protected_path',
                           'approvals', 'named_checks', 'quiet_time', 'refused', 'outdated', 'stopped')),
  head_key   text        NULL CHECK (length(head_key) = 43 AND head_key ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  facts_key  text        NULL CHECK (length(facts_key) = 43 AND facts_key ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  attempt    uuid        NULL,
  refusals   integer     NOT NULL CHECK (refusals BETWEEN 0 AND 3),
  updated_at timestamptz NOT NULL,
  PRIMARY KEY (wg_id, epoch, tag),
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE,
  CONSTRAINT auto_merge_state_attempt CHECK ((state = 'merging') = (attempt IS NOT NULL)
    AND (attempt IS NULL OR (head_key IS NOT NULL AND facts_key IS NOT NULL)))
);

CREATE TRIGGER auto_merge_release_history AFTER UPDATE OR DELETE ON hub.auto_merge_release
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id', '', '', '');
CREATE TRIGGER pr_link_auto_merge_history AFTER UPDATE OR DELETE ON hub.pr_link_auto_merge
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', '', '');
CREATE TRIGGER auto_merge_state_history AFTER UPDATE OR DELETE ON hub.auto_merge_state
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', '', '');

REVOKE ALL ON hub.auto_merge_release, hub.pr_link_auto_merge, hub.auto_merge_state FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.auto_merge_release, hub.pr_link_auto_merge, hub.auto_merge_state TO {writer};
