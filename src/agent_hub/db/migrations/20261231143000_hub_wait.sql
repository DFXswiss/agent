-- 20261231143000_hub_wait: what the hub's own work waited for, kept without the log (#4724, 08-monitoring.md section 3)
-- requires: 20261218193348_access_pending
--
-- On 2026-12-31 the queue of the access decisions stood still twice, and the log of the process, the only place that
-- names a slow wait, reached back 13 minutes. The hub now keeps for itself which lock was waited for, which of its own
-- works held it and where that work was (`agent_hub.db.lockwatch`): one row per minute, kind, subject and holder, which
-- the samples of that minute raise.
--
-- A ring: `slot` is one of 2,000 places, and a new row takes the place of the oldest one, so the table never grows and
-- nothing is deleted. Code locations, names of routes and jobs, counts and times only: no statement, no ID of a session,
-- a task or a person.
--
-- Additive: the previous hub code neither reads nor writes it.

CREATE TABLE hub.hub_wait (
  slot           integer     PRIMARY KEY CHECK (slot BETWEEN 0 AND 1999),
  minute         timestamptz NOT NULL,
  kind           text        NOT NULL CHECK (kind IN ('lock', 'queue')),
  subject        text        NOT NULL CHECK (octet_length(subject) BETWEEN 1 AND 64),
  holder         text        NOT NULL CHECK (octet_length(holder) BETWEEN 1 AND 256),
  holder_state   text        NOT NULL CHECK (octet_length(holder_state) <= 64),
  place          text        NOT NULL CHECK (octet_length(place) <= 1024),
  samples        integer     NOT NULL CHECK (samples > 0),
  waiting        integer     NOT NULL CHECK (waiting >= 0),
  waited_seconds real        NOT NULL CHECK (waited_seconds >= 0),
  held_seconds   real        NOT NULL CHECK (held_seconds >= 0),
  seen_at        timestamptz NOT NULL,
  UNIQUE (minute, kind, subject, holder)
);
CREATE INDEX hub_wait_seen ON hub.hub_wait (seen_at);
REVOKE ALL ON hub.hub_wait FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.hub_wait TO {writer};
