-- 20261229120000_owner_head_writes: the heads the platform's writes published, and the merge requests that used a merge owner's exemption (ADR-695, addendum of 2026-12-29)
-- requires: 20261228161500_org_merge_owner
--
-- `hub.core_head_write` keeps, per succeeded `github.push` or `github.rebase` of a session, the head it published in a
-- listed core repository (`agent_hub.automerge.heads`): the repository, the branch and the head the device named with
-- the operation's `succeeded` transition. A row is never changed or deleted. A merge owner's exemption
-- (`agent_hub.automerge.owners.HEAD_OWN`) holds only for a pull request whose present head such a row of a task of that
-- person names, and no row of a task of anybody else names its head or, since the pull request was opened, its branch:
-- the hub's own record proves who wrote the head, the absence of a record proves nothing.
--
-- `hub.merge_request.owner_exempt` marks a request whose last assessment lifted a merge owner's exemption: the
-- executor checks that person's authority again right before the write and at every look at it in GitHub's merge queue
-- (`agent_hub.merging.executor`).
--
-- Additive: the previous hub code neither reads nor writes the table or the column, whose default is false.

CREATE TABLE hub.core_head_write (
  operation_id  uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  task_id       uuid        NOT NULL,
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  branch        text        NOT NULL CHECK (octet_length(branch) BETWEEN 1 AND 255),
  head_sha      text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  at            timestamptz NOT NULL
);

CREATE INDEX core_head_write_branch ON hub.core_head_write (repo_id, branch, at) INCLUDE (task_id);
CREATE INDEX core_head_write_head ON hub.core_head_write (repo_id, head_sha) INCLUDE (task_id);

ALTER TABLE hub.merge_request ADD COLUMN owner_exempt boolean NOT NULL DEFAULT false;

REVOKE ALL ON hub.core_head_write FROM PUBLIC;
GRANT SELECT, INSERT ON hub.core_head_write TO {writer};
