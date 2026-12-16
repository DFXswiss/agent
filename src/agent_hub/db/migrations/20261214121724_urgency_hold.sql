-- 20261214121724_urgency_hold: the holds of main sessions by their task's urgency while the free subscription quota of their organization is low (ADR-1148 section 6)
--
-- One row per hold of a main session (`agent_hub.urgency.store`): the urgency of its task and the threshold of that
-- urgency (`low` 10, `normal` 6, `high` 3 percent; `urgent` is never held), the variant of the figure the session draws
-- on (`general`, or `fable` for a session on a model of that family), the figure (`free_percent`, percent) with the
-- time of its oldest reading (`measured_at`) at the hold, and when it began (`held_at`). Its end sets `released_at`,
-- `release_cause` (`figure`, `urgency`, `no_figure`, `switch_off`, `access`, `quota_wait`, `ended`) and the figure at
-- the release (`release_percent`, null where the hub read none). At most one open row per session
-- (`urgency_hold_open`).
--
-- The hub does not delete (E-66): the grants hold no DELETE, the writer only inserts a row and sets its end. Sessions,
-- tasks and organizations are plain IDs without a foreign key. Additive: the previous hub code starts on this schema
-- and never reads the new table.

CREATE TABLE hub.urgency_hold (
  id              uuid        PRIMARY KEY,
  session_id      uuid        NOT NULL,
  task_id         uuid        NOT NULL,
  org_id          uuid        NOT NULL,
  urgency         text        NOT NULL CHECK (urgency IN ('low', 'normal', 'high')),
  threshold       real        NOT NULL CHECK (threshold > 0 AND threshold <= 100),
  variant         text        NOT NULL CHECK (variant IN ('general', 'fable')),
  free_percent    real        NOT NULL CHECK (free_percent >= 0 AND free_percent <= 100),
  measured_at     timestamptz NOT NULL,
  held_at         timestamptz NOT NULL,
  released_at     timestamptz NULL,
  release_cause   text        NULL CHECK (release_cause IN ('figure', 'urgency', 'no_figure', 'switch_off', 'access',
                                                            'quota_wait', 'ended')),
  release_percent real        NULL CHECK (release_percent >= 0 AND release_percent <= 100),
  CHECK ((released_at IS NULL) = (release_cause IS NULL)),
  CHECK (released_at IS NULL OR released_at >= held_at),
  CHECK (release_percent IS NULL OR released_at IS NOT NULL)
);
CREATE UNIQUE INDEX urgency_hold_open ON hub.urgency_hold (session_id) WHERE released_at IS NULL;
CREATE INDEX urgency_hold_task ON hub.urgency_hold (task_id, held_at);
CREATE INDEX urgency_hold_org ON hub.urgency_hold (org_id) WHERE released_at IS NULL;

REVOKE ALL ON hub.urgency_hold FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.urgency_hold TO {writer};
