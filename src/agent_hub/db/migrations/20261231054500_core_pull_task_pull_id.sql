-- 20261231054500_core_pull_task_pull_id: a registered creation or adoption of a core pull request keeps GitHub's ID of the pull request it names, so a later incarnation of the repository under the same name does not inherit it by that ID (ADR-695, addendum of 2026-12-31)
-- requires: 20261226091500_auto_merge_not_admin
--
-- A device names a core pull request by the name of its repository and its number (`POST /v1/device/pr-involvement`,
-- `pull`). The hub keeps one row of `hub.core_repo` per name and one row of `hub.core_pull` per number: when the
-- repository is replaced under the same name, the new pull request of a number takes the place of the old one, and a
-- `created` row of the old one - written before the replacement, or registered late after it - would count as the
-- creation of the new one (`agent_hub.automerge.owners.CORE`, `agent_hub.automerge.admins.CORE`).
--
-- `pull_id` is GitHub's immutable ID of the pull request the operation created or took over (`result.id` of
-- `github.create_pull_request`), which a newer device sends as `pull.id`; only for the roles `created` and `adopted`,
-- null for every other row, for every row of an older device and for every row before this migration. Whose pull
-- request it is reads it against the mirror of the present pull request (`hub.gh_pull.id` and its creation time)
-- before a creation counts for an exemption; a row without it is decided by the times, which leaves the gap the
-- addendum names, and a row of anybody else counts against the exemption whatever it names
-- (`agent_hub.automerge.admins.creation_counts`). Additive: the previous hub code starts on this schema and writes rows
-- without the column, which the reads decide as rows of an older device.

ALTER TABLE hub.core_pull_task ADD COLUMN pull_id bigint
  CONSTRAINT core_pull_task_pull_id_check CHECK (pull_id IS NULL OR (pull_id >= 1 AND role IN ('created', 'adopted')));
