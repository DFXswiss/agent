-- 0085_pr_watch: the hub keeps the merge state of every linked pull request of an open task and the conflict notice a
-- session could not take yet (ADR-608; 02-data-model.md section 2.4, 03-api.md section 6.1 `GET`/`POST
-- /v1/device/pr-watch`).
--
-- The hub still cannot read the index: a row names its link only by `(wg_id, epoch, tag)` of `hub.pr_link`.
-- `pr_link_watch` is what the device of the task's newest main session last read at GitHub: `state` (`clean`,
-- `conflict`, `checking` while GitHub has not computed it or the device could not read the link, or `merged`/`closed`
-- once it ended), `conflict_key` (an opaque HMAC under a key of the workgroup over the base tip, the head and the
-- link's tag of a conflict, never the SHAs themselves; equal keys are the same conflict), `checked_at` (the hub's time
-- of the newest report that read the pull request; for a link whose first report was `checking`, that report's time),
-- `polled_at` (the hub's time of the newest report at all, also of a `checking` one that read nothing new; it orders
-- the assignment, so a link that cannot be read does not stay first), `conflict_since` (the hub's time since which
-- the link has been in a conflict without a break, also across newer conflict keys) and `told_key`/`told_at`/`told_session_id`: the conflict a session of the task was told of, when
-- and which session. `pr_link_notice` holds at most one conflict notice per link that waits for a session: the text
-- and the person it acts for, sealed by the device under a key of the workgroup and bound to the link and the task
-- (04-crypto.md section 4.11b); it goes when a session took it, when the conflict ended or when a newer conflict
-- replaced it. Rows of a link go with the link. Nothing exists before the first report: the migration changes nothing
-- for anybody.

CREATE TABLE hub.pr_link_watch (
  wg_id           uuid        NOT NULL,
  epoch           integer     NOT NULL,
  tag             text        NOT NULL,
  state           text        NOT NULL CHECK (state IN ('clean', 'conflict', 'checking', 'merged', 'closed')),
  conflict_key    text        NULL CHECK (length(conflict_key) = 43 AND conflict_key ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  checked_at      timestamptz NOT NULL,
  polled_at       timestamptz NOT NULL,
  conflict_since  timestamptz NULL,
  told_key        text        NULL CHECK (length(told_key) = 43 AND told_key ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  told_at         timestamptz NULL,
  told_session_id uuid        NULL,
  PRIMARY KEY (wg_id, epoch, tag),
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE,
  CONSTRAINT pr_link_watch_conflict CHECK ((state = 'conflict') = (conflict_key IS NOT NULL)
    AND (state = 'conflict') = (conflict_since IS NOT NULL)),
  CONSTRAINT pr_link_watch_told CHECK ((told_key IS NULL) = (told_at IS NULL)
    AND (told_key IS NULL) = (told_session_id IS NULL))
);

CREATE TABLE hub.pr_link_notice (
  wg_id        uuid        NOT NULL,
  epoch        integer     NOT NULL,
  tag          text        NOT NULL,
  task_id      uuid        NOT NULL REFERENCES hub.task (id) ON DELETE CASCADE,
  conflict_key text        NOT NULL CHECK (length(conflict_key) = 43 AND conflict_key ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  sealed       text        NOT NULL CHECK (length(sealed) BETWEEN 1 AND 24000 AND sealed ~ '^[A-Za-z0-9_-]*$'),
  created_at   timestamptz NOT NULL,
  PRIMARY KEY (wg_id, epoch, tag),
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE
);
CREATE INDEX pr_link_notice_task ON hub.pr_link_notice (task_id);

REVOKE ALL ON hub.pr_link_watch, hub.pr_link_notice FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.pr_link_watch, hub.pr_link_notice TO {writer};
