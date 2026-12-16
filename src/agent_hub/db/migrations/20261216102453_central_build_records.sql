-- 20261216102453_central_build_records: the central secret kinds registry_token and github_app and the root-signed build rules of the image builds (ADR-538 section 4c, step P4, Q3)
-- requires: 20261212130514_central_secrets
--
-- The image builds of branch heads move off the pool device (ADR-538 section 4c point 1). Two credentials become
-- central secrets, authored and signed by the platform root and sealed to the device key of every valid central
-- executor like the secrets of step P3 (`agent_hub.central.secretformat`, 04-crypto.md section 4.15e): the token of a
-- registry (`registry_token`, named by the registry host) and a private key of the GitHub App the executor reads a
-- head's tarball with (`github_app`, named by the App's slug). The hub stores ciphertext and opens none, so only the
-- kind CHECK widens.
--
-- The build rules name no secret: the hub schedules the builds (rule E-88), so it stores them in clear.
-- `build_rule` holds one version of one rule per row (`agent_hub.central.buildrule`, 04-crypto.md section 4.15i):
-- `rule` the rule's JSON, or NULL for a version with `removed`, which ends the rule; `sig` the platform root's signature over the fields,
-- so neither the hub nor anyone else names what is built or where it is pushed. Appended, never changed or deleted
-- (E-66); the newest version of a rule counts.
--
-- Every change is additive: the previous hub code starts on this schema and never writes the new kinds or rows.

ALTER TABLE hub.central_secret DROP CONSTRAINT central_secret_kind_check;
ALTER TABLE hub.central_secret ADD CONSTRAINT central_secret_kind_check
  CHECK (kind IN ('platform_model_key', 'platform_management_key', 'operator_subscription', 'registry_token',
                  'github_app'));

CREATE TABLE hub.build_rule (
  id         uuid        NOT NULL,
  version    integer     NOT NULL CHECK (version >= 1),
  label      text        NOT NULL CHECK (label ~ '^[A-Za-z0-9._-]+$' AND length(label) <= 64),
  removed    boolean     NOT NULL,
  rule       jsonb,
  created_at timestamptz NOT NULL,
  sig        bytea       NOT NULL CHECK (octet_length(sig) = 64),
  stored_at  timestamptz NOT NULL,
  PRIMARY KEY (id, version),
  CHECK (removed = (rule IS NULL))
);
-- the IDs whose versions carried a label (a label belongs to one ID for good, `agent_hub.central.build_rules.HELD`)
CREATE INDEX build_rule_label ON hub.build_rule (label, version DESC);

REVOKE ALL ON hub.build_rule FROM PUBLIC;
GRANT SELECT, INSERT ON hub.build_rule TO {writer};
