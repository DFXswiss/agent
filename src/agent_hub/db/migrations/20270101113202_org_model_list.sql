-- 20270101113202_org_model_list: the model list of an organization for each of its members, kept by a job so that no request computes it
-- requires: 20261218193348_access_pending
--
-- KONZEPT E-101 wants what a page shows kept in the hub's database before a page asks for it (ADR-5092). One row per
-- organization and person holds, in `listed`, what `GET /v1/orgs/{{org}}/models` shows - the person's default,
-- every model with its accesses and its result for a picker, the withheld models - and the time of its
-- computation. The jobs `models.lists_named` and `models.lists` (`agent_hub.models.lists`) alone write it, for every
-- active human member of an organization; the request reads the row by its key.
--
-- `due_at` is the earliest time the answer names as the end of a state (the release of a used-up quota, the end of a
-- deferral, the day a model is retired), null when it names none: the job computes the row again once it has passed,
-- so a state does not stay beyond its time.
--
-- `access_keys` is the JSON array of the access keys whose readings and limits the computation of the row read
-- (`agent_hub.models.limits.ACCESS_KEY`: `own:<owner>`, the ID of a subscription record): a write that stores a
-- reading or makes or ends a limit names its key, and the job computes the rows that hold it again at once (KONZEPT
-- E-105), instead of every row or none. Identifiers only.
--
-- The hub does not delete (E-66): the writer inserts a row and overwrites it with a newer computation; the row of a
-- person who left stays and is read by nobody, because the request checks the membership first. Organizations and
-- people are plain IDs without a foreign key. The table is derived, so no export carries it and the job's first passes
-- fill it.
--
-- `access_pending_personal` finds the kept changes of a person's settings and records by their time: the job computes
-- the lists of that person again right after them. It holds only the rows of these two occasions, which a person's
-- own action writes, never those of a device's push.
--
-- Additive: the previous hub code starts on this schema and never reads the new table.

CREATE TABLE hub.org_model_list (
  org_id      uuid        NOT NULL,
  user_id     uuid        NOT NULL,
  listed      jsonb       NOT NULL CHECK (jsonb_typeof(listed) = 'object'),
  due_at      timestamptz NULL,
  computed_at timestamptz NOT NULL,
  access_keys jsonb       NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(access_keys) = 'array'),
  PRIMARY KEY (org_id, user_id)
);

CREATE INDEX access_pending_personal ON hub.access_pending (user_id, requested_at)
  WHERE occasion IN ('owner', 'credential') AND user_id IS NOT NULL;

REVOKE ALL ON hub.org_model_list FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.org_model_list TO {writer};
