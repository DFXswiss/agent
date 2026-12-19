-- 20261219110644_merge_repo_scope: the merge tables check a repository's form; the organization's scope decides access
-- requires: 20261218170000_merge_requests
--
-- Access to a repository is a decision of the organization (the owner's clarification of 2026-12-19), never of a list
-- in the merge path or its schema: the hub admits a repository for a merge request only when it keeps that repository
-- for the organization, listed and coordinated (`agent_hub.merging.requests.PULL`, read again by the executor before
-- every write; the reader of ADR-1137 keeps the set); a grant is a person's permission for a name of that form, used
-- only within it. The two CHECKs of `20261218170000_merge_requests` that named eight repositories give way to a check of the form `owner/name` in lower case (`agent_hub.merging.REPO_NAME`). Every existing row keeps
-- its value and satisfies the new check. Additive for the previous hub code, which still names only repositories of
-- the form.

ALTER TABLE hub.merge_grant DROP CONSTRAINT merge_grant_repo_check;
ALTER TABLE hub.merge_grant ADD CONSTRAINT merge_grant_repo_check
  CHECK (repo ~ '^[a-z0-9_.-]{{1,100}}/[a-z0-9_.-]{{1,100}}$');
ALTER TABLE hub.merge_request DROP CONSTRAINT merge_request_repo_check;
ALTER TABLE hub.merge_request ADD CONSTRAINT merge_request_repo_check
  CHECK (repo ~ '^[a-z0-9_.-]{{1,100}}/[a-z0-9_.-]{{1,100}}$');
