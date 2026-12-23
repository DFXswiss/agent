-- 20261223075903_github_delivery_redelivery: the redelivery of the deliveries the ledger found missing (ADR-2032 S1c)
-- requires: 20261222182000_github_delivery_ledger
--
-- The job `deliveryledger.compare` (`agent_hub.deliveryledger`) asks GitHub to send a missing delivery again while the
-- switch `github_delivery_redelivery` is on (the owners' webhooks of open decision O-3 behind their own switch).
--
-- `gh_delivery_gap` gains the redelivery's state of a gap: `attempt_id`, GitHub's ID of the newest listed attempt of
-- the delivery when the gap opened (the ID a redelivery names; a gap of a version before this one has none and is never
-- asked); `asks`, how many redeliveries GitHub answered or left unanswered for it; `asked_at`, the last of them; and
-- `ask_at`, when it is due next (NULL: not to be asked - settled, a `signature` gap before a newer delivery of its hook
-- was accepted, or its asks spent). The three are a cursor of the gap: every ask stays in `gh_redelivery` (E-66). The
-- partial index `gh_delivery_gap_due` reads the due gaps of one hook in the order they are due.
--
-- `gh_hook_health` gains the bound of the asks per hour (`ask_hour`, the start of the hour of the hub's clock its count
-- belongs to, and `ask_count`), a cursor replaced by each ask.
--
-- `gh_redelivery`: one row per redelivery the hub sent to GitHub (or tried to send and got no answer), appended once
-- and never changed or deleted (E-66): the hook, the delivery and the attempt it named, when, GitHub's status (0: no
-- answer) and its outcome (`agent_hub.deliveryledger.listing.asked`, `no_answer`).

ALTER TABLE hub.gh_delivery_gap
  ADD COLUMN attempt_id bigint      CHECK (attempt_id > 0),
  ADD COLUMN asks       integer     NOT NULL DEFAULT 0 CHECK (asks >= 0),
  ADD COLUMN asked_at   timestamptz,
  ADD COLUMN ask_at     timestamptz,
  ADD CONSTRAINT gh_delivery_gap_ask_attempt CHECK (ask_at IS NULL OR attempt_id IS NOT NULL),
  ADD CONSTRAINT gh_delivery_gap_asked CHECK ((asks = 0) = (asked_at IS NULL));
CREATE INDEX gh_delivery_gap_due ON hub.gh_delivery_gap (hook, ask_at, id)
  WHERE closed_at IS NULL AND ask_at IS NOT NULL;
GRANT UPDATE (asks, asked_at, ask_at) ON hub.gh_delivery_gap TO {writer};

ALTER TABLE hub.gh_hook_health
  ADD COLUMN ask_hour  timestamptz,
  ADD COLUMN ask_count integer     NOT NULL DEFAULT 0 CHECK (ask_count >= 0);

CREATE TABLE hub.gh_redelivery (
  id          bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  hook        text        NOT NULL CHECK (hook ~ '^(app|owner):[a-z0-9][a-z0-9/-]{0,79}$'),
  delivery_id text        NOT NULL CHECK (delivery_id ~ '^[A-Za-z0-9-]{1,64}$'),
  attempt_id  bigint      NOT NULL CHECK (attempt_id > 0),
  asked_at    timestamptz NOT NULL,
  http_status integer     NOT NULL CHECK (http_status BETWEEN 0 AND 999),
  outcome     text        NOT NULL CHECK (outcome IN ('asked', 'gone', 'rate_limited', 'unauthorized', 'refused', 'no_answer'))
);

REVOKE ALL ON hub.gh_redelivery FROM PUBLIC;
GRANT SELECT, INSERT ON hub.gh_redelivery TO {writer};
