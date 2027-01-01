-- 20270101120000_merge_release_identity: the release of one pull request names the pull request it was given to, so another one of the same number never inherits it (ADR-1153)
-- requires: 20261230231200_merge_release
--
-- The hub keeps one row of `hub.core_repo` per name and one of `hub.core_pull` per number: when a repository is replaced
-- under the same name, the new pull request of a number takes the place of the old one, and a release found by the
-- repository and the number alone would hold for it. So the row keeps what the reader knew of the pull request at the
-- save, and a release counts only while the present pull request is that one
-- (`agent_hub.automerge.mergerules.PULL_RELEASE`):
-- - `pull_created_at` and `pull_author`: GitHub's creation time and author (`hub.core_pull.created_at`, `author`).
-- - `pull_node_id`: GitHub's immutable node ID (`hub.core_pull.node_id`), null while the reader has none.
--
-- A row from before this migration names no pull request and so releases none: the hub waits for Review 2 until an admin
-- releases the pull request again. No row is changed or deleted (E-66).
--
-- Additive: the previous hub code starts on this schema and writes rows without the columns, which release nothing.

ALTER TABLE hub.core_pull_merge_release
  ADD COLUMN pull_created_at timestamptz,
  ADD COLUMN pull_author text
    CONSTRAINT core_pull_merge_release_author_check CHECK (octet_length(pull_author) BETWEEN 1 AND 100),
  ADD COLUMN pull_node_id text
    CONSTRAINT core_pull_merge_release_node_check CHECK (octet_length(pull_node_id) BETWEEN 1 AND 128);
