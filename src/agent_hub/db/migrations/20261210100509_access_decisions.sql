-- 20261210100509_access_decisions: the model access the hub decided for a session, and the log of its decisions (KONZEPT E-73,
-- ADR-818 sections 1, 4 and 8; 02-data-model.md section 2.6).
--
-- `hub.session_access` holds the current access order of a session (ADR-818 section 5): `seq` grows with every new
-- order of the session, `kind` is the access kind (NULL: the session gets no access, `cause` names why), `source` tells
-- the owner's own record (`own`) from a further subscription (`shared`, `key` its record ID) and a token file of the
-- session's device (`file`, `key` = `operator:<label>`), `wait` names `until` and `dfx_choice` when nothing the session
-- may use is free. `applied` is true once a runner carries the order out; an order that is not applied is no placement and
-- counts for no later choice (ADR-818 section 7). One row per session, replaced by its newest order: the placements
-- of ADR-818 section 4 are counted from it (`session_access_key`). `placed_at` is since when the session is on the
-- subscription `key` names: a new order that keeps the subscription (a wait that ended, a runner that starts to obey)
-- keeps that time, so the session is counted once as a start in flight, not again with every order (NULL: the time
-- of the order, `decided_at`).
--
-- `hub.access_decision` is the append-only log of every decision (ADR-818 section 8): the session, its organization
-- and device, the trigger, the chosen access and every candidate among the organization's subscriptions with its key,
-- the reason it was not eligible (NULL: eligible), its free figure, the time of the reading behind it, the placements
-- counted and its rank. The hub does not delete (E-66): the grants hold no DELETE, the log's no UPDATE either, and the
-- session, the organization and the device are plain IDs without a foreign key, so no deletion elsewhere ever deletes
-- a decision or is blocked by one.
--
-- Every change is additive: the previous hub code starts on this schema and never reads the new tables.

CREATE TABLE hub.session_access (
  session_id  uuid        PRIMARY KEY,
  seq         integer     NOT NULL CHECK (seq >= 1),
  kind        text        NULL CHECK (kind IN ('subscription', 'api_key', 'platform')),
  source      text        NULL CHECK (source IN ('own', 'shared', 'file')),
  key         text        NULL CHECK (char_length(key) BETWEEN 1 AND 128),
  wait        jsonb       NULL CHECK (jsonb_typeof(wait) = 'object'),
  cause       jsonb       NOT NULL CHECK (jsonb_typeof(cause) = 'object'),
  applied     boolean     NOT NULL,
  decided_at  timestamptz NOT NULL,
  placed_at   timestamptz NULL,
  CHECK (source IS NULL OR kind IS NOT NULL),
  CHECK (key IS NULL OR source IN ('shared', 'file'))
);
CREATE INDEX session_access_key ON hub.session_access (key) WHERE key IS NOT NULL AND applied;

CREATE TABLE hub.access_decision (
  id          uuid        PRIMARY KEY,
  session_id  uuid        NOT NULL,
  seq         integer     NOT NULL CHECK (seq >= 1),
  org_id      uuid        NOT NULL,
  device_id   uuid        NOT NULL,
  trigger     text        NOT NULL CHECK (trigger ~ '^[a-z][a-z_]{{0,31}}$'),
  kind        text        NULL CHECK (kind IN ('subscription', 'api_key', 'platform')),
  source      text        NULL CHECK (source IN ('own', 'shared', 'file')),
  chosen      text        NULL CHECK (char_length(chosen) BETWEEN 1 AND 128),
  wait        jsonb       NULL CHECK (jsonb_typeof(wait) = 'object'),
  reason      text        NULL CHECK (reason ~ '^[a-z][a-z_]{{0,63}}$'),
  candidates  jsonb       NOT NULL CHECK (jsonb_typeof(candidates) = 'array'),
  applied     boolean     NOT NULL,
  decided_at  timestamptz NOT NULL,
  UNIQUE (session_id, seq)
);
CREATE INDEX access_decision_org ON hub.access_decision (org_id, decided_at);

REVOKE ALL ON hub.session_access FROM PUBLIC;
REVOKE ALL ON hub.access_decision FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.session_access TO {writer};
GRANT SELECT, INSERT ON hub.access_decision TO {writer};
