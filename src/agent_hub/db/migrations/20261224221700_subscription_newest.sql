-- 20261224221700_subscription_newest: the figures each subscription's newest sample gives from its time on, so the course of "net free" reads no sample
-- requires: 20261224093006_subscription_step_fill
--
-- The step tables (20261224091001_subscription_step) hold the figure of the newest sample before the end of every step
-- up to the one that holds the subscription's newest sample. Two values of the course were still computed from the
-- samples in the request (ADR-1191, ADR-2721): the step that holds now, whose figure is that of now and not of the
-- step's end, and every step after the newest sample, which nothing writes while no sample arrives. Both are the newest
-- sample's figure at a time after it. That figure changes only at times the sample itself names (the resets of its
-- windows, the releases of its states), so it is written once, with the sample, as the stretches between them:
--
-- - `subscription_newest`: one row per record and owner of its samples. `at` is the time of the owner's newest sample of
--   the record; from `starts[i]` (the first is `at`) until `starts[i + 1]` its figure is `general[i]`, with the switch
--   "Fable" on `fable[i]` (null: no figure), the last one without an end. A former owner's row stays apart. The rows go
--   with their record.
-- - `operator_newest`: the same per device, token file (`label`) and `read`: the newest sample that read the file and
--   the newest one that did not (a read one beats a newer one never read, as the page keeps the newest read).
--
-- The transaction that keeps a sample writes them (`agent_hub.subscriptions.steps`); a row takes only a sample that is
-- not older. The samples kept before get theirs from the job `subscriptions.fill_steps`, after its steps, in bounded
-- steps of its cursor `subscription_step_fill`: `newest_record`, `newest_owner` and `newest_device`, `newest_label` the
-- place of the last one done, `newest_records_done` and `newest_done` once the records and all of them are done.
-- Derived (rule E-66 class 3c): no history.

CREATE TABLE hub.subscription_newest (
  credential_id uuid               NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  owner_id      uuid               NOT NULL,
  at            timestamptz        NOT NULL,
  starts        timestamptz[]      NOT NULL,
  general       double precision[] NOT NULL,
  fable         double precision[] NOT NULL,
  PRIMARY KEY (credential_id, owner_id),
  CHECK (cardinality(starts) >= 1 AND starts[1] = at),
  CHECK (cardinality(general) = cardinality(starts) AND cardinality(fable) = cardinality(starts))
);

CREATE TABLE hub.operator_newest (
  device_id uuid               NOT NULL,
  label     text               NOT NULL CHECK (label <> ''),
  read      boolean            NOT NULL,
  at        timestamptz        NOT NULL,
  starts    timestamptz[]      NOT NULL,
  general   double precision[] NOT NULL,
  fable     double precision[] NOT NULL,
  PRIMARY KEY (device_id, label, read),
  CHECK (cardinality(starts) >= 1 AND starts[1] = at),
  CHECK (cardinality(general) = cardinality(starts) AND cardinality(fable) = cardinality(starts))
);

ALTER TABLE hub.subscription_step_fill
  ADD COLUMN newest_record       uuid    NULL,
  ADD COLUMN newest_owner        uuid    NULL,
  ADD COLUMN newest_records_done boolean NOT NULL DEFAULT false,
  ADD COLUMN newest_device       uuid    NULL,
  ADD COLUMN newest_label        text    NULL,
  ADD COLUMN newest_done         boolean NOT NULL DEFAULT false;

REVOKE ALL ON hub.subscription_newest FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_newest TO {writer};
REVOKE ALL ON hub.operator_newest FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.operator_newest TO {writer};
