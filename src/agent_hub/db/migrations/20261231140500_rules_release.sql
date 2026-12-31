-- 20261231140500_rules_release: the releases of pull requests that change rules documents, and the two reasons that hold such a pull request (ADR-4767)
-- requires: 20261228164000_person_offers
-- requires: 20261231064218_auto_merge_draft_holds
--
-- `hub.rules_release` keeps, per release, who released which pull request of a listed core repository at which head:
-- the person, the GitHub account they had, when the hub had read that account's right `admin` in the repository, and
-- the agent and the session that passed the release on (both null for the person's own browser). It counts only for the
-- repository, number and head it names (`agent_hub.automerge.rulesrelease`); a row is never changed or deleted.
--
-- The check of `hub.auto_merge_state.reason` is replaced by the list of 20261231064218_auto_merge_draft_holds with
-- `rules_mixed` and `rules_release` (contracts/enums/auto-merge-reasons.json); no row changes.
--
-- Additive: the previous hub code neither reads nor writes the table and writes only reasons the wider list holds.

CREATE TABLE hub.rules_release (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  number        integer     NOT NULL CHECK (number > 0),
  head_sha      text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  person_id     uuid        NOT NULL,
  account_id    bigint      NOT NULL CHECK (account_id > 0),
  role_read_at  timestamptz NOT NULL,
  agent_id      uuid,
  session_id    uuid,
  released_at   timestamptz NOT NULL,
  UNIQUE (repo_id, number, head_sha, account_id, person_id)
);

REVOKE ALL ON hub.rules_release FROM PUBLIC;
GRANT SELECT, INSERT ON hub.rules_release TO {writer};

ALTER TABLE hub.auto_merge_state DROP CONSTRAINT auto_merge_state_reason_check;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_reason_check
  CHECK (reason IN ('workgroup_off', 'no_merge_account', 'unread', 'read_throttled', 'read_failed', 'not_tied',
    'not_core', 'not_read_yet', 'not_admin', 'not_eligible', 'closed', 'waits_for', 'earlier_open', 'no_change_yet', 'draft',
    'fork', 'release_base', 'base_not_allowed', 'draft_hold', 'guard', 'review1', 'review2', 'checks', 'migrations', 'not_mergeable',
    'changes_requested', 'pr_text', 'merge_criteria', 'protected_path', 'rules_mixed', 'rules_release', 'merge_method',
    'approvals', 'named_checks', 'quiet_time', 'heavy_rows', 'summary_missing', 'ready_writer_unavailable',
    'ready_stopped', 'ready_unread', 'executor_unavailable', 'out_of_scope', 'constraints_unjudged', 'refused',
    'outdated', 'stopped'));
