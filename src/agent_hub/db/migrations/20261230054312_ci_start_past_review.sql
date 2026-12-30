-- 20261230054312_ci_start_past_review: an admin starts the checks of a head whose Review 1 is missing, and a CI controller says that it does not serve a repository (ADR-4463)
-- requires: 20261228231658_ci_start_rerun
--
-- `ci_start.past_review` (boolean): the Review 1 of the head was missing and an admin of the organization passed over it
-- with this start. Such a start always has an actor and is no rerun, which needs no Review 1.
-- `ci_start.unserved_by` (uuid): the first device whose CI controller reported that it does not serve the repository of
-- the start; null: none did. The start stays open for another controller.
-- `ci_start.by_admin` (boolean): only the role of the organization let the person start checks in the workgroup, so the
-- controller takes the start with what its regular poll brought alone (KONZEPT E-93).
-- `ci_start.waiting` (text): what an open start waits for of that poll, as the controller reported it: `head_not_synced`
-- or `archive_not_synced`; null: nothing is known to be missing.
-- `ci_start.reason` takes three more values the controller judges: `other_workgroup` (another workgroup bears the head's
-- checks), `not_from_session` (no session of the platform created the pull request) and `pull_request_left` (the pull
-- request of a start past the review rule closed or got another head before the start was taken).
--
-- Additive: the constant defaults rewrite no row, and the checks only widen or fit every row, so they are added NOT
-- VALID and the table is not scanned. The previous hub code names its columns, so it reads and writes as before: it reads
-- a start past the review rule as an ordinary one, which the controller holds for the Review 1.

ALTER TABLE hub.ci_start ADD COLUMN past_review boolean NOT NULL DEFAULT false;
ALTER TABLE hub.ci_start ADD COLUMN unserved_by uuid;
ALTER TABLE hub.ci_start ADD COLUMN by_admin boolean NOT NULL DEFAULT false;
ALTER TABLE hub.ci_start ADD COLUMN waiting text;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_waiting_check
  CHECK (waiting IN ('head_not_synced', 'archive_not_synced')) NOT VALID;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_past_review
  CHECK (NOT past_review OR (actor_id IS NOT NULL AND NOT rerun)) NOT VALID;
ALTER TABLE hub.ci_start DROP CONSTRAINT ci_start_reason_check;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_reason_check
  CHECK (reason IN ('unknown_check', 'other_workgroup', 'not_from_session', 'pull_request_left')) NOT VALID;
