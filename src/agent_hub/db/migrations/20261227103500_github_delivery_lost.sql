-- 20261227103500_github_delivery_lost: what GitHub's deliveries can no longer bring, by its time (ADR-2939, ADR-2032)
-- requires: 20261223202833_github_delivery_redelivery
--
-- A build of the facts of a merge takes the comments, reviews and draft events of a pull request from the webhook
-- mirror only while no delivery of them was lost since the pull request was opened (`agent_hub.automerge.mirrored`). An
-- open gap says so, and a gap closed `settled`, `expired` or `import` says it as well: its delivery was never stored.
--
-- `gh_delivery_gap` gains `repository_id`, GitHub's ID of the repository its list names for the delivery (NULL: none, or
-- a gap opened before this migration), written once with the gap, so a loss counts only for the pull requests of that
-- repository. `gh_delivery_gap_given_up` holds the gaps closed without their delivery, by hook, repository, event
-- and GitHub's time.
--
-- `gh_hook_health` gains `unlisted_until`, the hub's time of the newest walk that followed more than GitHub's three days
-- without a complete one: GitHub no longer lists what it sent in between, so a delivery sent before that time can be
-- missing without a gap. `import_at` says the same only until the import is no longer shown. NULL: never. A row that
-- shows such an import now takes its time; the ledger is younger than two such spans, so no earlier one is unknown.
--
-- The gaps are the refused and failed deliveries of a few days, so the index is built at once and needs no build outside
-- the transaction. The previous hub code reads and writes as before.

ALTER TABLE hub.gh_hook_health ADD COLUMN unlisted_until timestamptz;
UPDATE hub.gh_hook_health SET unlisted_until = import_at WHERE import_reason = 'window';
ALTER TABLE hub.gh_delivery_gap ADD COLUMN repository_id bigint CHECK (repository_id > 0);
CREATE INDEX gh_delivery_gap_given_up ON hub.gh_delivery_gap (hook, repository_id, event, delivered_at)
  WHERE closed_by IN ('settled', 'expired', 'import');
