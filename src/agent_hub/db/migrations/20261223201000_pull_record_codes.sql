-- 20261223201000_pull_record_codes: the codes of a closing and a notice record and the login a person-wait names (docs/platform/pull-request-records.md, "Closing and notice records")
-- requires: 20261223134000_pull_records
--
-- A record of the kinds `closing` and `notice` names its facts as codes of a closed list, which the page words from its
-- catalog; a notice that records a person-wait also names the person's GitHub login, as the label `waits-for:<login>`
-- names it on the pull request. The hub gives a `closing` record and its own notices (no session); a session gives its
-- notice through `github.update_issue` or `github.update_pull_request` (`agent_hub.operations.notice_records`), so a
-- `notice` may now have a session.
--
-- - `pull_record.codes`: `text[]`, NULL; only on a `closing` or `notice` record, one to three distinct codes of the
--   closed list (`agent_hub.records.lists.RECORD_CODES`; which codes a kind and giver take is checked by
--   `agent_hub.records.hub_records.check`). NULL on every existing row: a record written before names no codes, and the
--   page words it by its kind alone.
-- - `pull_record.login`: `text`, NULL; a GitHub login, only beside the code `waits_for` (a session's person-wait, which
--   requires it) or `waits_for_person` (the hub's count of a pull request that carries the label).
-- - `pull_record_giver` replaced: a `closing` record has no session, every kind but `notice` that is no `closing` has
--   one, and a `notice` has one exactly when a session gave it.
-- - `pull_record_closing_once`: one closing record with codes per pull request and head (the duplicate rule of the hub's
--   closing, `hub_records.closing`, `ON CONFLICT DO NOTHING`).
--
-- Two nullable columns on an append-only table and one partial unique index; the table's history, backup and bound stay
-- as registered by `20261223134000_pull_records` (`agent_hub.storage.bounds`, `agent_hub.backup.tables`): the new
-- columns travel with their rows. No existing row changes.

ALTER TABLE hub.pull_record
  ADD COLUMN codes text[] NULL,
  ADD COLUMN login text NULL,
  ADD CONSTRAINT pull_record_code_list CHECK (
    codes <@ ARRAY['finished', 'review1_carried', 'review2_carried', 'told', 'started', 'gave_up', 'waits_for_person',
      'review2_model', 'closed', 'waits_for']::text[]
  ),
  ADD CONSTRAINT pull_record_codes CHECK (
    codes IS NULL OR (
      cardinality(codes) BETWEEN 1 AND 3 AND array_ndims(codes) = 1 AND array_position(codes, NULL) IS NULL
      AND (session_id IS NULL OR codes <@ ARRAY['closed', 'waits_for']::text[])
      AND (session_id IS NOT NULL OR NOT codes && ARRAY['closed', 'waits_for']::text[])
    )
  ),
  ADD CONSTRAINT pull_record_code_kinds CHECK (codes IS NULL OR kind IN ('closing', 'notice')),
  ADD CONSTRAINT pull_record_login CHECK (
    login IS NULL OR (
      login ~ '^[A-Za-z0-9][A-Za-z0-9-]{{0,38}}$' AND codes && ARRAY['waits_for', 'waits_for_person']::text[]
    )
  ),
  ADD CONSTRAINT pull_record_waits_for CHECK (codes IS NULL OR NOT 'waits_for' = ANY (codes) OR login IS NOT NULL),
  DROP CONSTRAINT pull_record_giver,
  ADD CONSTRAINT pull_record_giver CHECK (
    (kind = 'closing' AND session_id IS NULL) OR kind = 'notice'
    OR (kind NOT IN ('closing', 'notice') AND session_id IS NOT NULL)
  );

CREATE UNIQUE INDEX pull_record_closing_once ON hub.pull_record (repo_id, number, head_sha)
  WHERE kind = 'closing' AND codes IS NOT NULL;
