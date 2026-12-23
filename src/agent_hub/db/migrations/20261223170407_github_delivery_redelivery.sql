-- 20261223075903_github_delivery_redelivery: the redelivery of the deliveries the ledger found missing (ADR-2032 S1c)
-- requires: 20261222182000_github_delivery_ledger
--
-- The job `deliveryledger.compare` (`agent_hub.deliveryledger.redelivery`) asks GitHub to send a missing delivery again
-- while the switch `github_delivery_redelivery` is on (the owners' webhooks of decision O-3 behind their own switch).
--
-- `gh_delivery_gap` gains the redelivery's state of a gap: `attempt_id`, GitHub's ID of the newest listed attempt of
-- the delivery when the gap opened (the ID a redelivery names; a gap of a version before this one has none and is never
-- asked); `asks`, how many redeliveries were sent for it as the gap's own (counted before the request leaves; an answer
-- that is the hook's - a rate limit, a refusal of the App, GitHub's own failure - takes its ask back); `asked_at`, the
-- last of them; `ask_at`, when it is due next (NULL: not due - settled, a `signature` gap waiting for a delivery its hook
-- accepts, or its asks spent); `ask_pending`, an ask counted whose answer is not recorded yet (a pass that ended between
-- the request and the record leaves it, and the next pass records it `unrecorded`). The four are a cursor of the gap:
-- every answer stays in `gh_redelivery` (E-66). `gh_delivery_gap_due` reads the due gaps of one hook in the order they
-- are due, `gh_delivery_gap_to_arm` the `signature` gaps still to be made due (fewer than 5 asks, the
-- `askstore.MAX_ASKS` its test pins), `gh_delivery_gap_pending` the unrecorded asks.
--
-- `gh_hook_health` gains the newest delivery of the hook the hub stored and GitHub listed accepted (`accepted_at`), the
-- hold of the hook's asks after an answer that is the hook's (`ask_hold_until`, `ask_holds` in a row), and whether the
-- webhook posts to this hub (`address_state` `ours` or `foreign_address`, read at `address_at`), and the accepted
-- delivery up to which its `signature` gaps were made due (`armed_through`: the arm runs again only after a newer one).
--
-- `gh_redelivery_budget`: one row per identity GitHub counts the asks against (`app:<App ID>`, `installation:<ID>`): the
-- asks of the current hour of the hub's clock (`hour_start`, `this_hour`) and of the hour before (`last_hour`), from
-- which the rolling hour is estimated; a cursor replaced by each ask.
--
-- `gh_owner_hooks`: one row per organization whose webhooks the ledger read (decision O-3): when, how many it listed,
-- how many post to this hub, how many it follows (a cap), whether the list was cut and the read's last error; a cursor.
--
-- `gh_redelivery`: one row per redelivery the hub sent to GitHub, appended once with GitHub's answer and never changed or
-- deleted (E-66): the hook, the delivery and the attempt it named, when, GitHub's status (0: none) and its outcome
-- (`agent_hub.deliveryledger.listing.asked`, `no_answer`, `unrecorded`).

ALTER TABLE hub.gh_delivery_gap
  ADD COLUMN attempt_id  bigint      CHECK (attempt_id > 0),
  ADD COLUMN asks        integer     NOT NULL DEFAULT 0 CHECK (asks >= 0),
  ADD COLUMN asked_at    timestamptz,
  ADD COLUMN ask_at      timestamptz,
  ADD COLUMN ask_pending boolean     NOT NULL DEFAULT false,
  ADD CONSTRAINT gh_delivery_gap_ask_attempt CHECK (ask_at IS NULL OR attempt_id IS NOT NULL),
  ADD CONSTRAINT gh_delivery_gap_asked CHECK ((asks = 0) = (asked_at IS NULL)),
  ADD CONSTRAINT gh_delivery_gap_pending CHECK (NOT ask_pending OR asks > 0);
CREATE INDEX gh_delivery_gap_due ON hub.gh_delivery_gap (hook, ask_at, id)
  WHERE closed_at IS NULL AND ask_at IS NOT NULL;
CREATE INDEX gh_delivery_gap_to_arm ON hub.gh_delivery_gap (hook, delivered_at)
  WHERE closed_at IS NULL AND reason = 'signature' AND ask_at IS NULL AND attempt_id IS NOT NULL AND asks < 5;
CREATE INDEX gh_delivery_gap_pending ON hub.gh_delivery_gap (hook) WHERE ask_pending;
GRANT UPDATE (asks, asked_at, ask_at, ask_pending) ON hub.gh_delivery_gap TO {writer};

ALTER TABLE hub.gh_hook_health
  ADD COLUMN accepted_at    timestamptz,
  ADD COLUMN ask_hold_until timestamptz,
  ADD COLUMN ask_holds      integer     NOT NULL DEFAULT 0 CHECK (ask_holds >= 0),
  ADD COLUMN address_state  text        CHECK (address_state IN ('ours', 'foreign_address')),
  ADD COLUMN address_at     timestamptz,
  ADD COLUMN armed_through  timestamptz,
  ADD CONSTRAINT gh_hook_health_address CHECK ((address_state IS NULL) = (address_at IS NULL));

CREATE TABLE hub.gh_redelivery_budget (
  identity   text        PRIMARY KEY CHECK (identity ~ '^(app|installation):[1-9][0-9]{0,19}$'),
  hour_start timestamptz NOT NULL,
  this_hour  integer     NOT NULL DEFAULT 0 CHECK (this_hour >= 0),
  last_hour  integer     NOT NULL DEFAULT 0 CHECK (last_hour >= 0),
  updated_at timestamptz NOT NULL
);

REVOKE ALL ON hub.gh_redelivery_budget FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_redelivery_budget TO {writer};

CREATE TABLE hub.gh_owner_hooks (
  org          text        PRIMARY KEY CHECK (org ~ '^[a-z0-9][a-z0-9-]{0,38}$'),
  read_at      timestamptz NOT NULL,
  listed       integer     NOT NULL CHECK (listed >= 0),
  posting_here integer     NOT NULL CHECK (posting_here >= 0),
  followed     integer     NOT NULL CHECK (followed >= 0),
  cut          boolean     NOT NULL,
  error        text        CHECK (error ~ '^[a-z][a-z_]{0,63}$'),
  updated_at   timestamptz NOT NULL
);

REVOKE ALL ON hub.gh_owner_hooks FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_owner_hooks TO {writer};

CREATE TABLE hub.gh_redelivery (
  id          bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  hook        text        NOT NULL CHECK (hook ~ '^(app|owner):[a-z0-9][a-z0-9/-]{0,79}$'),
  delivery_id text        NOT NULL CHECK (delivery_id ~ '^[A-Za-z0-9-]{1,64}$'),
  attempt_id  bigint      NOT NULL CHECK (attempt_id > 0),
  asked_at    timestamptz NOT NULL,
  http_status integer     NOT NULL CHECK (http_status BETWEEN 0 AND 999),
  outcome     text        NOT NULL CHECK (outcome IN ('asked', 'gone', 'refused', 'forbidden', 'rate_limited',
                                                      'unauthorized', 'server_error', 'no_answer', 'unrecorded'))
);

REVOKE ALL ON hub.gh_redelivery FROM PUBLIC;
GRANT SELECT, INSERT ON hub.gh_redelivery TO {writer};
