-- 20261228114003_renewal_claim: which device may renew a login at the provider, and which could not open one
--
-- The provider replaces the refresh token with every renewal, so two devices that renew the same login at once can end
-- it. The device the hub names for an owner (`agent_hub.usage.polling`) can change while a renewal is under way, so the
-- device asks the hub for the renewal first (`POST /v1/device/renewal-claims`, `agent_hub.credentials.claims`).
--
-- renewal_claim: the newest claim of each device on a record. While it is younger than the bound of the code, no other
-- device gets one on the record, whatever version it has by then; `version` is the one it was granted for.
--
-- quota_unopened: the newest version of a record a device could not open for its reading. While the record still has
-- that version and the row is young, the election prefers a device without one.
--
-- Both are short-lived state: a row is replaced in place and goes with its record. Every change is additive: the
-- previous hub code starts on this schema and never reads the tables.

CREATE TABLE hub.renewal_claim (
  credential_id uuid        NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  device_id     uuid        NOT NULL,
  version       integer     NOT NULL CHECK (version >= 1),
  claimed_at    timestamptz NOT NULL,
  PRIMARY KEY (credential_id, device_id)
);

CREATE TABLE hub.quota_unopened (
  credential_id uuid        NOT NULL REFERENCES hub.credential (id) ON DELETE CASCADE,
  device_id     uuid        NOT NULL,
  version       integer     NOT NULL CHECK (version >= 1),
  failed_at     timestamptz NOT NULL,
  PRIMARY KEY (credential_id, device_id)
);

REVOKE ALL ON hub.renewal_claim, hub.quota_unopened FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.renewal_claim, hub.quota_unopened TO {writer};
