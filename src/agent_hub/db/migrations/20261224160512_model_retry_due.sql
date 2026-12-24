-- 20261224160512_model_retry_due: the open mark of a model credential write that left attempts of its owner's tasks for after its answer (ADR-2431)
--
-- A write of a model credential (`PUT /v1/me/credentials/{kind}`, `PUT /v1/device/credentials/{owner}/{kind}`)
-- creates the attempts of at most five tasks of its owner that failed `model_access_unavailable` itself and leaves the
-- others to the scheduler's worker, which holds them only in memory (ADR-2431, amending ADR-079 section 4). This table
-- is the durable mark of such a write, written in the write's own transaction under the owner's advisory lock
-- (`agent_hub.sessions.model_retry.after_credential`) exactly when it left a task it did not continue: the worker
-- (`model_retry.continue_later`) and the job `scheduler.reschedule` (`model_retry.catch_up`) continue the owner's tasks
-- whose newest main session failed for that reason before `written_at`, and mark the row done. No other write of a
-- credential (a key rotation, an org-owned subscription moving to a user, the re-seal of an org's key) writes it, so
-- none of them starts an attempt.
--
-- - `model_retry_due`: one row per owner (a user, or an organization whose subscription was written), overwritten by
--   every write that leaves tasks (`written_at` the newest write, `writes` one higher, `done_at` NULL); open while
--   `done_at` is NULL. A write that left nothing marks an open row done in its own transaction (it continued every task
--   the row named). The worker and the job mark a row done only when every task was continued or refused by the rules
--   and `writes` is still the one they read, so a write during their pass keeps it open. Never deleted (KONZEPT E-66);
--   no grant holds DELETE. A pass continues at most `model_retry.RETRY_BATCH` tasks: `after_at` and `after_id` are the
--   `(state_at, id)` of the last task the pass of this row handled (the start, `-infinity` and the zero UUID, until
--   then), so the next pass - the worker's next entry for the owner, or the job - reads the tasks after it, also when
--   the rules refused every task before it; `raised` says a pass of this row passed over a task whose attempt raised, so
--   the row stays open and its next pass begins at the start again. Every write that leaves tasks resets all three.
-- - `model_retry_due_open`: the open rows by owner, the job's bounded batch from its cursor; done rows are not in it,
--   so the job's read does not grow with the history.
--
-- Additive only: a new table, empty. The previous hub code neither reads nor writes it.

CREATE TABLE hub.model_retry_due (
  owner_id    uuid        PRIMARY KEY,
  written_at  timestamptz NOT NULL,
  done_at     timestamptz,
  writes      bigint      NOT NULL DEFAULT 0 CHECK (writes >= 0),
  after_at    timestamptz NOT NULL DEFAULT '-infinity',
  after_id    uuid        NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',
  raised      boolean     NOT NULL DEFAULT false
);

CREATE INDEX model_retry_due_open ON hub.model_retry_due (owner_id) WHERE done_at IS NULL;

REVOKE ALL ON hub.model_retry_due FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.model_retry_due TO {writer};
