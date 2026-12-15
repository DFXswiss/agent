-- 20261215092422_urgency_figure: the figure of an organization per variant as the hub last computed it for the urgency hold (ADR-1148 section 7)
-- requires: 20261214121724_urgency_hold
--
-- One row per organization and variant (`general`, `fable`; `agent_hub.urgency.store.keep_figure`): the figure of
-- the organization's free subscription quota in percent (`free_percent`) with the time of its oldest reading
-- (`measured_at`), both null when the organization has no figure, and when the hub computed it (`computed_at`). The
-- hub computes the figure where the rule decides - a hold that begins writes the figure it was held at - and the job
-- `urgency.sweep` every 60 seconds for every organization with an open hold of a live session, with the one
-- computation of `agent_hub.subscriptions.summary`; `GET /v1/tasks/{task}` and `GET /v1/me/subscriptions/summary` only
-- read the stored row (ADR-1191 section 4: a figure the hub keeps up to date instead of computing it per request).
--
-- The hub does not delete (E-66): the grants hold no DELETE, the writer inserts a row and overwrites it with a newer
-- computation. Organizations are plain IDs without a foreign key. Additive: the previous hub code starts on this schema
-- and never reads the new table.

CREATE TABLE hub.urgency_figure (
  org_id       uuid        NOT NULL,
  variant      text        NOT NULL CHECK (variant IN ('general', 'fable')),
  free_percent real        NULL CHECK (free_percent >= 0 AND free_percent <= 100),
  measured_at  timestamptz NULL,
  computed_at  timestamptz NOT NULL,
  PRIMARY KEY (org_id, variant),
  CHECK ((free_percent IS NULL) = (measured_at IS NULL))
);

-- The start of an organization's current period of holds - its oldest open hold of a live session - is read by the
-- task answer in index order (`urgency_hold_since`), so it stays one short index scan however many holds are open.
CREATE INDEX urgency_hold_since ON hub.urgency_hold (org_id, held_at) WHERE released_at IS NULL;

REVOKE ALL ON hub.urgency_figure FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.urgency_figure TO {writer};
