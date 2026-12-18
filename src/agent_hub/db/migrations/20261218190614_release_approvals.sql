-- 20261218190614_release_approvals: two approvals with passkeys of a merge into a release base (ADR-1684)
-- requires: 20261218170000_merge_requests
-- requires: 20261216011500_approval_passkey
--
-- `release_approval` is one approval of exactly one head of a pull request into a release base (`staging`, `main`),
-- signed with an approval passkey of ADR-849 section 5 (`hub.approval_passkey`) in the SSHSIG namespace `dfx-release`
-- (`agent_hub.merging.release_approvals`). The merge executor of ADR-1660 writes a merge into a release base only while
-- two distinct passkeys approved exactly the request's pinned head, each of a person who holds an open release grant
-- (`hub.merge_grant`) of the workgroup for the repository and base at the time of the check, and is not retired.
--
-- An approval is never changed or deleted (rule E-66): the writer may only read and insert, and the trigger keeps a
-- row an owner's statement would change. The unique key makes a repeated approval of one passkey a no-op and holds the
-- executor's count (its prefix `org_id, repo, number, head_sha`). Additive: the previous hub code ignores the table.

CREATE TABLE hub.release_approval (
  id             uuid        PRIMARY KEY,
  org_id         uuid        NOT NULL,
  wg_id          uuid        NOT NULL,
  repo           text        NOT NULL CHECK (repo IN ('dfxswiss/agent', 'dfxswiss/app', 'dfxswiss/backend',
                               'dfxswiss/front-api', 'dfxswiss/wallet-api', 'dfxswiss/packages', 'dfxswiss/docs',
                               'dfxswiss/intern')),
  number         integer     NOT NULL CHECK (number > 0),
  base           text        NOT NULL CHECK (lower(base) IN ('staging', 'main') AND base ~ '^[A-Za-z0-9._/-]{{1,255}}$'),
  head_sha       text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  credential_id  bytea       NOT NULL CHECK (octet_length(credential_id) BETWEEN 1 AND 1023),
  approved_by    uuid        NOT NULL,
  signature      text        NOT NULL CHECK (octet_length(signature) BETWEEN 1 AND 16384),
  created_at     timestamptz NOT NULL
);
CREATE UNIQUE INDEX release_approval_once ON hub.release_approval (org_id, repo, number, head_sha, credential_id);

CREATE TRIGGER release_approval_history AFTER UPDATE OR DELETE ON hub.release_approval
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '');

REVOKE ALL ON hub.release_approval FROM PUBLIC;
GRANT SELECT, INSERT ON hub.release_approval TO {writer};
