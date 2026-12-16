-- 20261216134418_central_builds: the central image builds of the build rules (ADR-538 section 4c)
--
-- The hub runs the loop of the build rules (ADR-538 section 4c point 2, rule E-88): every head of a rule's branch it
-- builds is a build, and every state of a build is one row of `central_build` (`agent_hub.centralbuilds.loop`), appended
-- and never changed or deleted (E-66); the newest row of a build counts. A row names the rule (its ID, the version in
-- force and its label), the image (two rules of one image build one commit once), the head, the state with its
-- reason, the executor and the device of the build's placement, the counts of placements and retries the section bounds
-- (at most four placements and five retries per head), and once the device built it, the size and SHA-256 of the image
-- archive the executor checks.
--
-- `central_build_read` keeps what the hub's read of a rule's branch gave when it differs from the newest row of the rule:
-- the head, or GitHub's code, message and HTTP status of a failed read and of a branch that does not exist, with the
-- App account's quota as the read left it (remaining, limit, reset), so such a rule is shown with GitHub's error once
-- until it changes (ADR-538 section 4c point 2, ADR-1316 section 4).
--
-- Every change is additive: the previous hub code starts on this schema and never reads or writes the new tables.

CREATE TABLE hub.central_build (
  id          uuid        NOT NULL,
  seq         integer     NOT NULL CHECK (seq >= 1),
  rule_id     uuid        NOT NULL,
  version     integer     NOT NULL CHECK (version >= 1),
  label       text        NOT NULL CHECK (label ~ '^[A-Za-z0-9._-]+$' AND length(label) <= 64),
  image       text        NOT NULL CHECK (length(image) BETWEEN 3 AND 255),
  head        text        NOT NULL CHECK (head ~ '^[0-9a-f]{40}$'),
  state       text        NOT NULL CHECK (state IN ('waiting', 'judge', 'fetch', 'placing', 'building', 'upload',
                                                    'publish', 'superseded', 'published', 'retagged', 'unchanged',
                                                    'failed', 'error')),
  reason      text        CHECK (reason ~ '^[a-z][a-z0-9_]{0,63}$'),
  executor_id uuid,
  device_id   uuid,
  placements  integer     NOT NULL CHECK (placements BETWEEN 0 AND 4),
  retries     integer     NOT NULL CHECK (retries BETWEEN 0 AND 5),
  size        bigint      CHECK (size >= 0),
  sha256      text        CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  at          timestamptz NOT NULL,
  n           bigserial   NOT NULL UNIQUE,
  PRIMARY KEY (id, seq)
);
-- the rows of a rule in the order they were written, newest first (`agent_hub.centralbuilds.store.NEWEST`)
CREATE INDEX central_build_rule ON hub.central_build (rule_id, n DESC);

CREATE TABLE hub.central_build_read (
  id           bigserial   PRIMARY KEY,
  rule_id      uuid        NOT NULL,
  head         text        CHECK (head ~ '^[0-9a-f]{40}$'),
  failure      text        CHECK (failure ~ '^[a-z][a-z0-9_]{0,63}$'),
  failure_text text        CHECK (length(failure_text) <= 200),
  status       integer     CHECK (status BETWEEN 100 AND 599),
  quota_remaining integer  CHECK (quota_remaining >= 0),
  quota_limit  integer     CHECK (quota_limit >= 0),
  quota_reset  timestamptz,
  at           timestamptz NOT NULL,
  CHECK ((head IS NULL) <> (failure IS NULL))
);
CREATE INDEX central_build_read_rule ON hub.central_build_read (rule_id, id DESC);

REVOKE ALL ON hub.central_build, hub.central_build_read FROM PUBLIC;
GRANT SELECT, INSERT ON hub.central_build, hub.central_build_read TO {writer};
GRANT USAGE ON SEQUENCE hub.central_build_n_seq, hub.central_build_read_id_seq TO {writer};
