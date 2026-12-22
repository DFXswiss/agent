-- 20261222181539_github_hook_kind: the kinds owner and app of a GitHub webhook (ADR-1937 W2, ADR-2032 S2)
-- requires: 0100_github_webhooks
-- requires: 20261214184152_handoff_failed_count
-- requires: 20261219114809_github_app_installation
--
-- A hook gets a kind (ADR-1937 section 4.3): an `owner` hook is a GitHub owner's own webhook and speaks only for that
-- owner, as every hook did so far; an `app` hook is the webhook of a GitHub App, whose one secret GitHub signs the
-- deliveries of every installation with, so it speaks for the installations of its App (`app_id`) that a public
-- organization of the platform has bound (`hub.github_app.installation_id`, ADR-1759 section 1) - an unverified choice
-- of that organization's admin until package S5 of ADR-2032. Every existing hook becomes an `owner` hook (the column's
-- default), so nothing changes for a delivery of today; the webhook route reads the kind while the switch
-- `github_hook_kinds` is on (`agent_hub.webhooks.routes`). For an `app` hook `owner` names the GitHub account the App
-- belongs to: it is no owner its deliveries are checked against, and the owner-keyed readers (the feed's hooks, the
-- budgets' silent owners) read `owner` hooks only.
--
-- The index `github_app_installations` serves the one lookup of a delivery's installation after its signature verified,
-- in the first statement of the transaction that stores it (`agent_hub.webhooks.store.BOUND_LOCK`, with the order's
-- lock), so the route keeps its statements.
--
-- `github_delivery_count` takes the outcome `handoff_skipped`: a relayed delivery of an `app` hook that the relay
-- does not hand to the pull reader on purpose, counted by its reason (`app_hook`,
-- `agent_hub.webhooks.relay.APP_HOOK_HANDOFF`).
-- Every value the check took before it still takes.
-- Additive: the previous hub code reads neither column, writes no new outcome and runs on this schema unchanged; no row
-- is deleted (E-66).

ALTER TABLE hub.github_hook ADD COLUMN kind text NOT NULL DEFAULT 'owner' CHECK (kind IN ('owner', 'app'));
ALTER TABLE hub.github_hook ADD COLUMN app_id bigint NULL CHECK (app_id > 0);
ALTER TABLE hub.github_hook ADD CONSTRAINT github_hook_kind_app CHECK ((kind = 'app') = (app_id IS NOT NULL));
CREATE INDEX github_app_installations ON hub.github_app (app_id, installation_id) WHERE installation_id IS NOT NULL;
ALTER TABLE hub.github_delivery_count
  DROP CONSTRAINT github_delivery_count_outcome_check,
  ADD CONSTRAINT github_delivery_count_outcome_check
    CHECK (outcome IN ('received', 'refused', 'handoff_failed', 'handoff_skipped'));
