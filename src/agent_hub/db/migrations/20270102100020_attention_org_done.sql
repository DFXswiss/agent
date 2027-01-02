-- 20270102100020_attention_org_done: the tasks closed since the start of a person's day per organization, and how many other organizations have some, kept by a job so that no request counts them
-- requires: 0001_hub
-- requires: 0021_task_attention
-- requires: 20270102011540_attention_org_total
--
-- "Finished today" of `GET /v1/me/attention/organizations` was the one situation the hub still counted while it
-- answered (KONZEPT E-101): its day begins at the local midnight of the browser, which the hub did not store.
-- `attention_org_day` keeps the starts a person's browsers named, and `attention_org_done` per person, start and
-- organization what `attention_org_total` holds of the open tasks. The job `attention.organizations`
-- (`agent_hub.attention.organizations`) counts both tables with the same marks.
--
-- A start that was never named is stored by the request that names it, which answers no number; the request wakes the job
-- with its commit, and the job tells the person when it counted. The job removes a start once it is older than a request
-- may name. Additive: the previous hub code starts on this schema and names neither table.

CREATE TABLE hub.attention_org_day (
  person_id uuid        NOT NULL,
  since     timestamptz NOT NULL,
  asked_at  timestamptz NOT NULL,  -- when a request named the start first
  counted   boolean     NOT NULL DEFAULT false,
  PRIMARY KEY (person_id, since)
);
CREATE INDEX attention_org_day_since ON hub.attention_org_day (since);
-- what the job has to count first
CREATE INDEX attention_org_day_new ON hub.attention_org_day (asked_at) WHERE NOT counted;
REVOKE ALL ON hub.attention_org_day FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.attention_org_day TO {writer};

CREATE TABLE hub.attention_org_done (
  person_id uuid        NOT NULL,
  since     timestamptz NOT NULL,
  org_id    uuid        NOT NULL,
  tasks     integer     NOT NULL CHECK (tasks >= 0),
  others    integer     NOT NULL CHECK (others >= 0),  -- the person's other organizations with such tasks
  PRIMARY KEY (person_id, since, org_id),
  FOREIGN KEY (person_id, since) REFERENCES hub.attention_org_day (person_id, since) ON DELETE CASCADE
);
REVOKE ALL ON hub.attention_org_done FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.attention_org_done TO {writer};
