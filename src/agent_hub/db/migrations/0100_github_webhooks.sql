-- 0100_github_webhooks: GitHub's webhooks into the hub (ADR-798 addendum 1; 02-data-model.md section 2.7,
-- 03-api.md sections 4.17 and 6.1).
--
-- - `github_hook`: one row per webhook a platform operator registered for a GitHub owner (an organization or a user
--   account): the hub's own random secret, which GitHub signs every delivery with (`X-Hub-Signature-256`), and the
--   owner whose repositories its deliveries may name. The hub creates the secret itself and shows it once; it never
--   leaves the hub otherwise and never reaches a device (rule E-62). Retiring a hook sets `retired_at` (a rotation
--   keeps the old secret valid until then); the row stays (E-66).
-- - `github_delivery`: one row per verified delivery, append-only, its GitHub delivery ID unique (the replay guard):
--   the event, its action and what the platform routes by - repository, head commit, pull request number, state - and
--   the time GitHub names in the payload (`sent_at`, for the lag), never the payload itself. `seq` orders the device
--   feed (`GET /v1/device/github-events`): one above the highest, taken under a transaction lock, so a row commits in
--   the order of its `seq` and a reader that went past a `seq` never misses an earlier one committed later.
-- - `github_delivery_count`: the received deliveries per UTC day and event and the refused ones per UTC day and reason
--   (counters only: a refused delivery's body is nothing the hub may trust), for the monitoring textfile, which so never
--   counts the deliveries themselves.
--
-- Every change is additive: the previous hub code starts on this schema and never reads the tables. The grants hold no
-- DELETE.

CREATE TABLE hub.github_hook (
  id          uuid        PRIMARY KEY,
  owner       text        NOT NULL CHECK (owner ~ '^[a-z0-9][a-z0-9-]{{0,38}}$'),
  secret      bytea       NOT NULL CHECK (octet_length(secret) = 32),
  created_at  timestamptz NOT NULL,
  created_by  uuid        NOT NULL,
  retired_at  timestamptz,
  CHECK (retired_at IS NULL OR retired_at >= created_at)
);
CREATE INDEX github_hook_owner ON hub.github_hook (owner, created_at DESC);

CREATE TABLE hub.github_delivery (
  seq          bigint      PRIMARY KEY CHECK (seq > 0),
  delivery_id  text        NOT NULL UNIQUE CHECK (octet_length(delivery_id) BETWEEN 1 AND 64),
  hook_id      uuid        NOT NULL,
  event        text        NOT NULL CHECK (event ~ '^[a-z_]{{1,32}}$'),
  action       text        CHECK (action ~ '^[a-z_]{{1,32}}$'),
  repo         text        CHECK (octet_length(repo) BETWEEN 3 AND 140),
  head_sha     text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  number       integer     CHECK (number > 0),
  state        text        CHECK (state ~ '^[a-z_]{{1,32}}$'),
  sent_at      timestamptz,
  received_at  timestamptz NOT NULL
);
CREATE INDEX github_delivery_hook ON hub.github_delivery (hook_id, seq DESC);
CREATE INDEX github_delivery_received ON hub.github_delivery (received_at);

CREATE TABLE hub.github_delivery_count (
  day      date    NOT NULL,
  outcome  text    NOT NULL CHECK (outcome IN ('received', 'refused')),
  reason   text    NOT NULL CHECK (reason ~ '^[a-z_]{{1,32}}$'),
  count    bigint  NOT NULL CHECK (count >= 0),
  PRIMARY KEY (day, outcome, reason)
);

REVOKE ALL ON hub.github_hook FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_hook TO {writer};
REVOKE ALL ON hub.github_delivery FROM PUBLIC;
GRANT SELECT, INSERT ON hub.github_delivery TO {writer};
REVOKE ALL ON hub.github_delivery_count FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_delivery_count TO {writer};
