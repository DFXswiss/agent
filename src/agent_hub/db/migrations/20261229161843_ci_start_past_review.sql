-- 20261229161843_ci_start_past_review: an admin of the organization starts the checks of a head whose Review 1 is missing (ADR-4405)
-- requires: 20261228231658_ci_start_rerun
--
-- `ci_start.past_review` (boolean): the Review 1 of the head was missing and an admin passed over it with this start.
-- Such a start always has an actor and is never a rerun, which needs no Review 1.
-- `ci_start.awaits_head` (boolean): the hub kept another head of the pull request when the start was stored, so the start
-- waits until the hub's next observation of the pull request.
-- `ci_start.awaits_review` (boolean): the start was judged by a Review 1 record that did not count yet, because the hub
-- did not keep its head; no controller reads the start before a clean Review 1 record of the head counts.
-- The new reason `other_workgroup`: the CI controller attributes the head's checks to another workgroup than the start's.
-- The constant defaults rewrite no row; the checks are added NOT VALID, so the table is not scanned, and every existing
-- row fits them. The previous hub code writes and reads as before.

ALTER TABLE hub.ci_start ADD COLUMN past_review boolean NOT NULL DEFAULT false;
ALTER TABLE hub.ci_start ADD COLUMN awaits_head boolean NOT NULL DEFAULT false;
ALTER TABLE hub.ci_start ADD COLUMN awaits_review boolean NOT NULL DEFAULT false;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_past_review
  CHECK (NOT past_review OR (actor_id IS NOT NULL AND NOT rerun)) NOT VALID;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_awaits_review
  CHECK (NOT awaits_review OR (awaits_head AND NOT past_review AND NOT rerun)) NOT VALID;
ALTER TABLE hub.ci_start DROP CONSTRAINT ci_start_reason_check;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_reason_check
  CHECK (reason IN ('unknown_check', 'other_workgroup')) NOT VALID;
