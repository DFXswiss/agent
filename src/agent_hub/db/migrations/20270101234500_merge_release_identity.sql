-- 20270101234500_merge_release_identity: a release holds only for the pull request it was given to, by GitHub's immutable IDs, so another one of the same number never inherits it (ADR-1153)
-- requires: 20261230231200_merge_release
--
-- The hub keeps one row of `hub.core_repo` per name and one of `hub.core_pull` per number: when a repository is replaced
-- under the same name, the new pull request of a number takes the place of the old one, and a release found by the
-- repository and the number alone would hold for it. So both releases are proven by an ID GitHub never gives twice
-- (`agent_hub.automerge.mergerules.PULL_RELEASE`, `TASK_RELEASE`); without one on either side nothing is released:
-- - `core_pull_merge_release.pull_node_id`: GitHub's node ID of the pull request an admin released
--   (`hub.core_pull.node_id` at the save).
-- - `core_pull.github_id`: GitHub's database ID of the present pull request of the number, written with every
--   `pull_request` delivery and every read. The link of a task that created or adopted a pull request names the same ID
--   (`hub.core_pull_task.pull_id`).
--
-- A row from before this migration names no pull request and so releases none: the hub waits for Review 2 until an admin
-- releases the pull request again, and a released task counts for a pull request from its next delivery or read on. No
-- row is changed or deleted (E-66).
--
-- Additive: the previous hub code starts on this schema and writes rows without the columns, which release nothing.

ALTER TABLE hub.core_pull_merge_release
  ADD COLUMN pull_node_id text
    CONSTRAINT core_pull_merge_release_node_check CHECK (octet_length(pull_node_id) BETWEEN 1 AND 128);

ALTER TABLE hub.core_pull
  ADD COLUMN github_id bigint
    CONSTRAINT core_pull_github_id_check CHECK (github_id > 0);
