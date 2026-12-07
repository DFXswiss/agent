-- 0081_pr_involvement: every task and session that took part in a pull request, with its role and time (ADR-650;
-- 02-data-model.md section 2.4, 03-api.md sections 4.6 and 6.1).
--
-- The hub still cannot read the index: a row names its pull request only by the opaque `(wg_id, epoch, tag)` of
-- `hub.pr_link` (04-crypto.md section 4.11), and `sealed` is the body of section 4.11a bound to the row's workgroup,
-- epoch, tag, task and origin, so a reader proves that the row names the pull request it asked for. There is no
-- foreign key to `pr_link`: a pull request a platform session commented on or pushed to without opening it has no
-- link and is still involved.
--
-- `id` is the operation of the device's row (`POST /v1/device/pr-involvement`, `session_id` set: the hub checks that
-- the operation is the session's and that its type allows the role) or an ID the person's client chose
-- (`POST /v1/workgroups/<wg>/pr-involvement`, `user_id` set: a person asked the task to work on it). `at` is the hub's
-- time of the operation's end (`hub.operation.finished_at`), for a person's row the hub's time of the request.
-- Rows go with their task. Nothing exists before the first registration; the runners register every succeeded
-- operation of their store once, the older ones too (the back-fill).

CREATE TABLE hub.pr_involvement (
  id         uuid        PRIMARY KEY,
  wg_id      uuid        NOT NULL,
  epoch      integer     NOT NULL CHECK (epoch >= 1),
  tag        text        NOT NULL CHECK (length(tag) = 43 AND tag ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  task_id    uuid        NOT NULL REFERENCES hub.task (id) ON DELETE CASCADE,
  session_id uuid        NULL,
  user_id    uuid        NULL,
  role       text        NOT NULL CHECK (role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts',
                           'commented', 'reviewed', 'updated', 'merged', 'read', 'asked')),
  sealed     text        NOT NULL CHECK (length(sealed) = 379 AND sealed ~ '^[A-Za-z0-9_-]*[AEIMQUYcgkosw048]$'),
  at         timestamptz NOT NULL,
  created_at timestamptz NOT NULL,
  CONSTRAINT pr_involvement_origin CHECK ((session_id IS NULL) <> (user_id IS NULL)),
  CONSTRAINT pr_involvement_asked CHECK ((role = 'asked') = (user_id IS NOT NULL))
);
CREATE INDEX pr_involvement_pull ON hub.pr_involvement (wg_id, epoch, tag, at, id);
CREATE INDEX pr_involvement_task ON hub.pr_involvement (task_id);

REVOKE ALL ON hub.pr_involvement FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.pr_involvement TO {writer};
