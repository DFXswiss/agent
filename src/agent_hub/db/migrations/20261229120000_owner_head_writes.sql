-- 20261229120000_owner_head_writes: the heads the platform's writes published, and the merge requests that used a merge owner's exemption (ADR-695, addendum of 2026-12-29)
-- requires: 20261228161500_org_merge_owner
--
-- `hub.core_head_write` keeps, per succeeded `github.push` or `github.rebase` of a session, what the hub knows of the
-- head it published (`agent_hub.automerge.heads`): the listed core repository, the branch and the head the device named
-- with the operation's `succeeded` transition, or - `open` - that the device named nothing (an older runner, or one
-- without the hub's list yet), so the hub cannot know which pull request the write changed. An open row ends with the
-- operation's involvement row (`agent_hub.contexts.involvement.register`), which attributes the write as before; the
-- hub deletes it then. A row with a head is never changed. A merge owner's exemption (`agent_hub.automerge.owners`)
-- does not hold for a pull request whose branch or head a task of anybody else wrote, nor while a write of the
-- organization by a task of anybody else stays open.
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
  repo_id       uuid        REFERENCES hub.core_repo (id),
  branch        text        CHECK (octet_length(branch) BETWEEN 1 AND 255),
  head_sha      text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  open          boolean     NOT NULL,
  at            timestamptz NOT NULL,
  CHECK ((repo_id IS NULL) = (branch IS NULL) AND (repo_id IS NULL) = (head_sha IS NULL)),
  CHECK (open = (repo_id IS NULL))
);

CREATE INDEX core_head_write_branch ON hub.core_head_write (repo_id, branch, at) INCLUDE (task_id) WHERE NOT open;
CREATE INDEX core_head_write_head ON hub.core_head_write (repo_id, head_sha) INCLUDE (task_id) WHERE NOT open;
CREATE INDEX core_head_write_open ON hub.core_head_write (org_id, at) INCLUDE (task_id) WHERE open;

CREATE TRIGGER core_head_write_history AFTER UPDATE OR DELETE ON hub.core_head_write
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'operation_id', '', '', '');

ALTER TABLE hub.merge_request ADD COLUMN owner_exempt boolean NOT NULL DEFAULT false;

REVOKE ALL ON hub.core_head_write FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.core_head_write TO {writer};
