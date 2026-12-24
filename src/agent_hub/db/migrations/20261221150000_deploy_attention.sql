-- 20261221150000_deploy_attention: the attention records of open deploy requests and the notification deploy.attention (ADR-849 section 7)
-- requires: 20261219165955_deploy_mailbox
-- requires: 20261214221240_model_access_none
--
-- An open deploy request is the newest proposal of a target that is not retired, whose `not_after` has not passed and
-- whose request ID no newer status names in `deployed` (ADR-849 section 7, `agent_hub.deploy.attention`). For every
-- open request the hub keeps one attention record per person to ask who reads the target's workgroup,
-- `needs_decision/approval` with the reference `deploy:<target>:<request ID>`. A target has at most one open request,
-- so a record is keyed by target and person; `request` names the request it asks for and `not_after` its expiry (the
-- job `deploy.attention` ends it then). The table is a projection like `hub.task_attention`: a pure function of the
-- target, its mailbox and the workgroup's access derives it, the hub deletes a record when it ends and the job
-- rebuilds a lost one; nothing in it is kept by decision.
-- `hub.notification.kind` takes `deploy.attention`, told once per request and person; the check is replaced NOT VALID
-- like every earlier change of the kind list, reading the kinds the check admits in the database it runs on (as
-- 20261214221240_model_access_none does). `notification_deploy` finds a person's earlier notice of a request, and
-- `deploy_entry_open` the proposals whose expiry has not passed (the job's look for open requests), and
-- `deploy_entry_proposal` and `deploy_entry_deployed` a target's newest proposal and the status that names it.
-- Additive: the previous hub code starts on this schema.

CREATE TABLE hub.deploy_attention (
  target_id  uuid        NOT NULL,
  user_id    uuid        NOT NULL,
  org_id     uuid        NOT NULL,
  wg_id      uuid        NOT NULL,
  request    text        NOT NULL CHECK (request ~ '^[0-9a-f]{{64}}$'),
  not_after  timestamptz NOT NULL,
  since      timestamptz NOT NULL,
  PRIMARY KEY (target_id, user_id)
);
-- a person's records in an organization, longest waiting first (`GET /v1/orgs/{org}/deploy-attention`, the counters)
CREATE INDEX deploy_attention_user ON hub.deploy_attention (user_id, org_id, since, target_id);
-- the records whose request expired (the job `deploy.attention`)
CREATE INDEX deploy_attention_expiry ON hub.deploy_attention (not_after);

REVOKE ALL ON hub.deploy_attention FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.deploy_attention TO {writer};

CREATE INDEX deploy_entry_open ON hub.deploy_entry (not_after) WHERE kind = 'proposal';
-- a target's newest proposal and a later status that names its request (`attention.open_request`, run by every append,
-- ask, retirement and the job): one index range each, whatever the length of the target's status history
CREATE INDEX deploy_entry_proposal ON hub.deploy_entry (target_id, seq) WHERE kind = 'proposal';
CREATE INDEX deploy_entry_deployed ON hub.deploy_entry (target_id, deployed, seq) WHERE kind = 'status';

DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT 'deploy.attention'
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;

CREATE INDEX notification_deploy ON hub.notification (recipient_id, ref) WHERE kind = 'deploy.attention';
