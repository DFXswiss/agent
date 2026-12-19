-- 20261218193348_access_pending: the pending model access decisions a request or a device push leaves for just after its answer
--
-- A change that can change which model access the live sessions of an owner or a task may use - the owner's settings,
-- the task's model or consent, a stored or removed record of a model access, a reading, observation or refusal a
-- device pushes - decides the access of those sessions again (ADR-818 section 6). Each session's decision walks its
-- accesses, so with many live sessions the request crossed 100 ms (ADR-1191 section 4, "accept and return"). The
-- request now writes its change and one row here in the same transaction, and the notification worker decides the
-- sessions just after the answer, one session per short transaction (`agent_hub.models.pending`); the periodic job
-- `models.access_pending` decides the rows left over after a restart. `GET /v1/me` counts a person's open rows.
--
-- One row per occasion, subject and trigger (`latest`): a later request on the same subject makes the row open again
-- with its own time and a new `pos`, so the table grows with the owners, tasks, sessions and accesses, never with the
-- requests. `pos` is the order in which the rows were opened - the order of the decisions - and lets the worker close
-- only the version it decided. `decided_at` null: open. A row whose decision failed stays open: `attempts` counts the
-- failed tries and `retry_at` is the time of the next (the worker and the job skip it until then); a reopening request
-- starts both again.
--
-- - `owner`: the owner's settings changed (`subject` the owner);
-- - `task`: the task's consent or model changed (`subject` the task);
-- - `session`: a device reported a fact about the session's access (`subject` the session);
-- - `access`: a reading of an access, or an answered request that ended its block, may serve the live sessions without
--   an access (`subject` the access key, `agent_hub.models.limits.ACCESS_KEY`);
-- - `credential`: a record of the owner's model access was stored or removed (`subject` names the owner, the kind and
--   the record; `user_id`, `kind`, `record_id` and `removed` carry them).
--
-- `user_id` is the person whose live sessions the row concerns: the owner of the settings or of the record (also for a
-- device's write of it), the person who changed the task's model or consent, the owner of the session a device reported
-- on, and the owner of an access key that names one (an own subscription, a further subscription's record); null only
-- for the platform's token files, which belong to no person. `GET /v1/me` serves the count of that person's open and
-- failed rows, and to a person with a platform role also those of the rows that name nobody. Additive: the previous hub code starts on this schema and ignores the table.

CREATE TABLE hub.access_pending (
  occasion     text        NOT NULL CHECK (occasion IN ('owner', 'task', 'session', 'access', 'credential')),
  subject      text        NOT NULL CHECK (octet_length(subject) BETWEEN 1 AND 512),
  trigger      text        NOT NULL CHECK (trigger ~ '^[a-z_]{{1,40}}$'),
  user_id      uuid,
  kind         text        CHECK (kind ~ '^[a-z_]{{1,40}}$'),
  record_id    uuid,
  removed      boolean     NOT NULL DEFAULT false,
  pos          bigint      GENERATED ALWAYS AS IDENTITY,
  requested_at timestamptz NOT NULL,
  decided_at   timestamptz,
  attempts     integer     NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  retry_at     timestamptz,
  PRIMARY KEY (occasion, subject, trigger),
  CHECK ((occasion = 'credential') = (kind IS NOT NULL)),
  CHECK (occasion = 'credential' OR (record_id IS NULL AND NOT removed))
);
-- the open rows in the order the worker and the job decide them
CREATE INDEX access_pending_open ON hub.access_pending (pos) WHERE decided_at IS NULL;
-- a person's open rows (`GET /v1/me`)
CREATE INDEX access_pending_user_open ON hub.access_pending (user_id) WHERE decided_at IS NULL AND user_id IS NOT NULL;

REVOKE ALL ON hub.access_pending FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.access_pending TO {writer};
