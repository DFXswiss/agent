-- 20261218170000_merge_requests: merge grants, merge requests and the merge freeze of the hub's single merge executor (ADR-1660)
-- requires: 20261216200512_auto_merge_orders
--
-- `merge_grant` lets exactly one person request merges of pull requests of exactly one repository into exactly one
-- base (deny by default, ADR-1660 section 1). Only the eight repositories of the owner's mandate are allowed; a release
-- base (`staging`, `main`) needs a grant with `release` true, and such a grant names only a release base. An admin of
-- the organization sets it and revokes it, never a session (`agent_hub.merging.grants`).
--
-- `merge_request` is one pinned merge: organization, workgroup, repository, number, base, head, actor, the covering
-- grant and the trusted policy version (section 2). At most one live request (`queued`, `running`) per pull request
-- (`merge_request_live`) and at most one running request per repository and base (`merge_request_running`, the
-- executor's serialization, section 4). `idempotency_key` makes a repetition of the same actor safe.
--
-- `merge_freeze` is the emergency stop of every merge of an organization (section 6).
--
-- The hub deletes no row (rule E-66): a grant is revoked, a request ends, a freeze is thawed, and every update keeps the
-- old values in `hub.row_history`. Additive: the previous hub code starts on this schema and ignores the tables.

CREATE TABLE hub.merge_grant (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  person_id   uuid        NOT NULL,
  repo        text        NOT NULL CHECK (repo IN ('dfxswiss/agent', 'dfxswiss/app', 'dfxswiss/backend',
                            'dfxswiss/front-api', 'dfxswiss/wallet-api', 'dfxswiss/packages', 'dfxswiss/docs',
                            'dfxswiss/intern')),
  base        text        NOT NULL CHECK (base ~ '^[A-Za-z0-9._/-]{{1,255}}$'),
  release     boolean     NOT NULL,
  until       timestamptz,
  set_by      uuid        NOT NULL,
  set_at      timestamptz NOT NULL,
  revoked_by  uuid,
  revoked_at  timestamptz,
  CHECK (release = (lower(base) IN ('staging', 'main'))),
  CHECK ((revoked_by IS NULL) = (revoked_at IS NULL))
);
CREATE INDEX merge_grant_wg ON hub.merge_grant (wg_id, set_at DESC, id DESC);
CREATE INDEX merge_grant_open ON hub.merge_grant (wg_id, person_id, repo, base) WHERE revoked_at IS NULL;

CREATE TABLE hub.merge_request (
  id               uuid        PRIMARY KEY,
  org_id           uuid        NOT NULL,
  wg_id            uuid        NOT NULL,
  repo             text        NOT NULL CHECK (repo IN ('dfxswiss/agent', 'dfxswiss/app', 'dfxswiss/backend',
                                 'dfxswiss/front-api', 'dfxswiss/wallet-api', 'dfxswiss/packages', 'dfxswiss/docs',
                                 'dfxswiss/intern')),
  number           integer     NOT NULL CHECK (number > 0),
  base             text        NOT NULL CHECK (base ~ '^[A-Za-z0-9._/-]{{1,255}}$'),
  head_sha         text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  actor_kind       text        NOT NULL CHECK (actor_kind IN ('user', 'hub')),
  actor_id         uuid,
  origin           text        NOT NULL CHECK (origin IN ('api', 'auto_merge', 'merge_order', 'coordinator')),
  grant_id         uuid,
  order_id         uuid,
  policy_version   text        CHECK (octet_length(policy_version) BETWEEN 1 AND 128),
  idempotency_key  text        NOT NULL CHECK (idempotency_key ~ '^[A-Za-z0-9_-]{{8,64}}$'),
  state            text        NOT NULL CHECK (state IN ('queued', 'running', 'merged', 'refused', 'cancelled', 'failed')),
  reason           text        CHECK (reason ~ '^[a-z_]{{1,40}}$'),
  cancel_requested boolean     NOT NULL DEFAULT false,
  attempts         integer     NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 10),
  lease_until      timestamptz,
  merge_sha        text        CHECK (merge_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  created_at       timestamptz NOT NULL,
  updated_at       timestamptz NOT NULL,
  ended_at         timestamptz,
  -- the fencing token of the claim that runs the request: a write of the executor matches it, so a worker whose lease
  -- ran out and whose request another worker claimed again changes nothing (ADR-1660 section 4)
  claim_id         uuid,
  CHECK ((actor_kind = 'user') = (actor_id IS NOT NULL)),
  CHECK (actor_kind <> 'user' OR (grant_id IS NOT NULL AND origin = 'api')),
  CHECK (actor_kind <> 'hub' OR origin <> 'api'),
  CHECK ((state = 'running') = (lease_until IS NOT NULL)),
  CHECK ((state = 'running') = (claim_id IS NOT NULL)),
  CHECK ((state IN ('merged', 'refused', 'cancelled', 'failed')) = (ended_at IS NOT NULL)),
  CHECK ((state = 'merged') = (merge_sha IS NOT NULL))
);
-- every key of the queue names the organization: one tenant never blocks or sees another's requests
CREATE UNIQUE INDEX merge_request_live ON hub.merge_request (org_id, repo, number) WHERE state IN ('queued', 'running');
CREATE UNIQUE INDEX merge_request_running ON hub.merge_request (org_id, repo, base) WHERE state = 'running';
CREATE UNIQUE INDEX merge_request_key_user ON hub.merge_request (wg_id, actor_id, idempotency_key)
  WHERE actor_kind = 'user';
CREATE UNIQUE INDEX merge_request_key_hub ON hub.merge_request (wg_id, origin, idempotency_key) WHERE actor_kind = 'hub';
CREATE INDEX merge_request_wg ON hub.merge_request (wg_id, created_at DESC, id DESC);
CREATE INDEX merge_request_wg_live ON hub.merge_request (wg_id, created_at DESC, id DESC)
  WHERE state IN ('queued', 'running');
CREATE INDEX merge_request_queued ON hub.merge_request (org_id, repo, base, created_at, id) WHERE state = 'queued';
CREATE INDEX merge_request_leased ON hub.merge_request (lease_until) WHERE state = 'running';

CREATE TABLE hub.merge_freeze (
  org_id  uuid        PRIMARY KEY,
  frozen  boolean     NOT NULL,
  set_by  uuid        NOT NULL,
  set_at  timestamptz NOT NULL
);

CREATE TRIGGER merge_grant_history AFTER UPDATE OR DELETE ON hub.merge_grant
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '');
CREATE TRIGGER merge_request_history AFTER UPDATE OR DELETE ON hub.merge_request
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '');
CREATE TRIGGER merge_freeze_history AFTER UPDATE OR DELETE ON hub.merge_freeze
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '');

REVOKE ALL ON hub.merge_grant, hub.merge_request, hub.merge_freeze FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.merge_grant, hub.merge_request, hub.merge_freeze TO {writer};
