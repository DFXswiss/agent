-- 20261221230824_core_pull_node_id: GitHub's node ID of a pull request, kept by the central reader (WP-29b, E-93)
-- requires: 20261221230823_core_pull_intent_hub
--
-- The hub's own Ready write (`agent_hub.prflow.ready`, GraphQL `markPullRequestReadyForReview`) needs the pull
-- request's node ID. The central reader asks GitHub for it with every read of a pull request (`agent_hub.pulls.graphql`
-- `PULL_QUERY`) and keeps it here, so the writer reads no node ID of its own outside the central synchronizer (E-93).
-- Additive: null until the reader reads the pull request again; an answer without one keeps the one read before.

ALTER TABLE hub.core_pull ADD COLUMN node_id text NULL CHECK (node_id ~ '^[A-Za-z0-9_=+/-]{1,128}$');
