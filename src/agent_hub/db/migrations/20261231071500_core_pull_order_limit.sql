-- 20261231071500_core_pull_order_limit: an order of the guard of open pull requests names the next step, and the end of its wakes and a silent device are recorded (ADR-1517 section 10)
-- requires: 20261219185000_open_pull_counts
-- requires: 20261228154800_core_pull_order_refused
--
-- The guard (`agent_hub.openpulls.store`) woke a task every hour without an end while nothing changed. It now gives a
-- bounded number of wakes per state (`agent_hub.openpulls.wakes`) and then records the order `limit`. A notice no
-- device took is no wake: it is recorded as the order `unheard`.
--
-- `hub.core_pull_order`:
-- - the kind `limit`: the wakes of a state are used up. It names its task and no session, as `gave_up` does, and a later
--   state of the same head may record it again, so it is none of the kinds of `core_pull_order_once`;
-- - the kind `unheard`: the device of the named session did not take a notice in time, so whether the agent still works
--   is unknown. `silent_since` is when that silence began, set exactly on this kind;
-- - `next_step`: one word for the step that was open when the order was made (`wakes.STEPS`), only on `notice`, `start`,
--   `limit` and `unheard`; null where the hub did not know it and on every existing row. No name and no personal data;
-- - `core_pull_order_limit` and `core_pull_order_unheard`: the attention record asks per task whether the guard gave up
--   (`wakes.limited`) and since when a device is silent (`wakes.silent`).
--
-- `hub.core_pull_wait`: at most one row per own pull request, what its next step waits for as the guard saw it last
-- (`wakes.seen`). A wait is dated by the first pass that saw it at this head, because every other time the hub has of it
-- moves with a push to the base. `awaited`: a word of `wakes.STEPS` or the ID of the session or operation that has the
-- step, null while nothing is awaited. `outdated_since`: since when the passes see no present next step of the pull
-- request, null while they do. Written only when a pass sees something else than the one before; an earlier wait is not
-- kept, since each order names its own step.
--
-- The hub does not delete (E-66): no row changes; the history triggers copy the whole row (`hub.keep_row()`), so they
-- need no change. The new CHECKs of the kind and the session admit every row the old ones did, so no stored row is read
-- for them (`NOT VALID`). The previous hub code names its columns and kinds, so it runs unchanged on this schema.

ALTER TABLE hub.core_pull_order DROP CONSTRAINT core_pull_order_kind_check;
ALTER TABLE hub.core_pull_order ADD CONSTRAINT core_pull_order_kind_check
  CHECK (kind IN ('notice', 'start', 'gave_up', 'waits', 'no_task', 'limit', 'unheard')) NOT VALID;
ALTER TABLE hub.core_pull_order DROP CONSTRAINT core_pull_order_session_check;
ALTER TABLE hub.core_pull_order ADD CONSTRAINT core_pull_order_session_check
  CHECK ((kind IN ('notice', 'start', 'unheard')) = (session_id IS NOT NULL)) NOT VALID;
ALTER TABLE hub.core_pull_order
  ADD COLUMN next_step text
  CONSTRAINT core_pull_order_next_step CHECK (
    next_step IS NULL OR (kind IN ('notice', 'start', 'limit', 'unheard') AND next_step ~ '^[a-z0-9_]{1,40}$')
  );
ALTER TABLE hub.core_pull_order
  ADD COLUMN silent_since timestamptz
  CONSTRAINT core_pull_order_silent_since CHECK ((kind = 'unheard') = (silent_since IS NOT NULL));
CREATE INDEX core_pull_order_limit ON hub.core_pull_order (task_id, ordered_at DESC) WHERE kind = 'limit';
CREATE INDEX core_pull_order_unheard ON hub.core_pull_order (task_id, ordered_at DESC) WHERE kind = 'unheard';

CREATE TABLE hub.core_pull_wait (
  pull_id        uuid        PRIMARY KEY REFERENCES hub.core_pull (id),
  org_id         uuid        NOT NULL,
  head_sha       text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  awaited        text        NULL CHECK (awaited ~ '^[a-z0-9_-]{1,40}$'),
  since          timestamptz NULL,
  outdated_since timestamptz NULL,
  CHECK ((awaited IS NULL) = (since IS NULL))
);

REVOKE ALL ON hub.core_pull_wait FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_wait TO {writer};
