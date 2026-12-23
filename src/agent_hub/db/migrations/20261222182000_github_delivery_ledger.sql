-- 20261222182000_github_delivery_ledger: the hook health and the gaps of GitHub's list of deliveries (ADR-2032 S1, W3 of ADR-1937)
-- requires: 20261221213000_github_delivery_raw
--
-- `gh_hook_health`: one row per webhook whose list of deliveries the hub compares (`hook`, `<kind>:<key>`: `app:<App
-- ID>` for the webhook of a GitHub App; `owner:<login>/<hook ID>` is reserved for the webhook of an owner, which open
-- decision O-3 of the plan keeps unlisted), written only by the job `deliveryledger.compare` (`agent_hub.deliveryledger`):
-- the lease of the one pass that compares it now (`lease_until`, `lease_holder`, the pass's own ID), how far the list was
-- compared (`compared_through`, GitHub's time of the newest listed delivery of the last complete walk, and
-- `compared_at`, the hub's time that walk ended; `swept_through`, the newest delivery of the last complete sweep), the
-- walk in progress (`walk_cursor`, GitHub's cursor of its next page; `walk_top_at`, `walk_started_at`, `walk_missing`,
-- `walk_floor`, `walk_sweep`, and `walk_accepted_at`, the newest delivery it saw GitHub list as accepted), the floor of
-- the hook's first walk (`first_floor`: nothing GitHub lists below it is ever compared), how far the
-- stored deliveries were read to close gaps (`stored_seq`, a `seq` of `github_delivery_raw`), the last list request
-- that GitHub answered (`listed_at`) or that failed (`error`, `error_at`), whether the last pass had no reading of the
-- App's budget (`budget_unknown`), an import a walk asked for (`import_reason`, `import_at`) and the gaps it still has to
-- close for it (`import_since` to `import_until`: the `failed` and `unstored` gaps that walk listed;
-- `import_before`: the `signature` gaps sent before the accepted delivery), and the open gaps by reason.
-- A cursor: each pass replaces its values; what it compared stays in `gh_delivery_gap` and `github_delivery_raw`.
--
-- `gh_delivery_gap`: one row per delivery GitHub lists that the hub does not hold (its delivery ID is not in
-- `github_delivery_raw`), appended once per hook and delivery and closed once: settled at once for a refusal the route
-- keeps (`request` for a `400`, `owner` for a `403`, `size` for a `413`), else open - `signature` for a `401`, `failed`
-- for every other answer or none, `unstored` for an answer `2XX` older than the ledger's settling time (the route answers
-- `2XX` only after the delivery is stored, so the hub lost it or another receiver answered) - until its delivery is
-- stored (`stored`), it is outside GitHub's three days (`expired`) or an import replaces it (`import`). An answer `409`
-- (the route's replay guard) is held. `http_status` is GitHub's recorded answer of the route (0: none). Never deleted
-- (E-66): the writer may insert and read, and update only `closed_at` and `closed_by` (its column grant), once.

CREATE TABLE hub.gh_hook_health (
  hook             text        PRIMARY KEY CHECK (hook ~ '^(app|owner):[a-z0-9][a-z0-9/-]{0,79}$'),
  kind             text        NOT NULL CHECK (kind IN ('app', 'owner')),
  created_at       timestamptz NOT NULL,
  updated_at       timestamptz NOT NULL,
  lease_until      timestamptz,
  lease_holder     uuid,
  compared_through timestamptz,
  compared_at      timestamptz,
  swept_through    timestamptz,
  walk_cursor      text        CHECK (walk_cursor ~ '^[A-Za-z0-9_=+/.-]+$' AND length(walk_cursor) <= 256),
  walk_top_at      timestamptz,
  walk_started_at  timestamptz,
  walk_missing     integer     NOT NULL DEFAULT 0 CHECK (walk_missing >= 0),
  walk_floor       timestamptz,
  walk_sweep       boolean     NOT NULL DEFAULT false,
  walk_accepted_at timestamptz,
  first_floor      timestamptz,
  stored_seq       bigint      CHECK (stored_seq >= 0),
  listed_at        timestamptz,
  error            text        CHECK (error ~ '^[a-z][a-z_]{0,63}$'),
  error_at         timestamptz,
  budget_unknown   boolean     NOT NULL DEFAULT false,
  import_reason    text        CHECK (import_reason IN ('missing', 'window')),
  import_at        timestamptz,
  import_since     timestamptz,
  import_until     timestamptz,
  import_before    timestamptz,
  open_failed      integer     NOT NULL DEFAULT 0 CHECK (open_failed >= 0),
  open_signature   integer     NOT NULL DEFAULT 0 CHECK (open_signature >= 0),
  open_unstored    integer     NOT NULL DEFAULT 0 CHECK (open_unstored >= 0),
  CHECK (hook LIKE kind || ':%'),
  CHECK ((lease_until IS NULL) = (lease_holder IS NULL)),
  CHECK ((error IS NULL) = (error_at IS NULL)),
  CHECK ((import_reason IS NULL) = (import_at IS NULL)),
  CHECK ((import_since IS NULL) = (import_until IS NULL)),
  CHECK (walk_cursor IS NULL OR walk_started_at IS NOT NULL)
);

REVOKE ALL ON hub.gh_hook_health FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_hook_health TO {writer};

CREATE TABLE hub.gh_delivery_gap (
  id               bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  hook             text        NOT NULL CHECK (hook ~ '^(app|owner):[a-z0-9][a-z0-9/-]{0,79}$'),
  delivery_id      text        NOT NULL CHECK (delivery_id ~ '^[A-Za-z0-9-]{1,64}$'),
  event            text        CHECK (event ~ '^[a-z][a-z0-9_]{0,63}$'),
  action           text        CHECK (action ~ '^[a-z][a-z0-9_]{0,63}$'),
  http_status      integer     NOT NULL CHECK (http_status BETWEEN 0 AND 999),
  reason           text        NOT NULL CHECK (reason IN ('failed', 'signature', 'unstored', 'request', 'owner', 'size')),
  delivered_at     timestamptz NOT NULL,
  listed_at        timestamptz NOT NULL,
  closed_at        timestamptz,
  closed_by        text        CHECK (closed_by IN ('stored', 'settled', 'expired', 'import')),
  UNIQUE (hook, delivery_id),
  CHECK ((closed_at IS NULL) = (closed_by IS NULL)),
  CHECK (reason NOT IN ('request', 'owner', 'size') OR closed_by = 'settled'),
  CHECK (closed_by IS DISTINCT FROM 'settled' OR reason IN ('request', 'owner', 'size'))
);
CREATE INDEX gh_delivery_gap_failed ON hub.gh_delivery_gap (hook, delivered_at)
  WHERE closed_at IS NULL AND reason = 'failed';
CREATE INDEX gh_delivery_gap_signature ON hub.gh_delivery_gap (hook, delivered_at)
  WHERE closed_at IS NULL AND reason = 'signature';
CREATE INDEX gh_delivery_gap_unstored ON hub.gh_delivery_gap (hook, delivered_at)
  WHERE closed_at IS NULL AND reason = 'unstored';
CREATE INDEX gh_delivery_gap_listed ON hub.gh_delivery_gap (hook, listed_at)
  WHERE closed_at IS NULL AND reason IN ('failed', 'unstored');

REVOKE ALL ON hub.gh_delivery_gap FROM PUBLIC;
GRANT SELECT, INSERT ON hub.gh_delivery_gap TO {writer};
GRANT UPDATE (closed_at, closed_by) ON hub.gh_delivery_gap TO {writer};
