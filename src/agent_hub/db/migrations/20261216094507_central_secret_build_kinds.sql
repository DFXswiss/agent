-- 20261216094507_central_secret_build_kinds: the central secret kinds registry_token, github_app and build_rule of the image builds (ADR-538 section 4c, step P4, Q3)
-- requires: 20261212130514_central_secrets
--
-- The image builds of the CI controller's loop move to the central executor (ADR-538 section 4c point 1): the token
-- of a registry (`registry_token`, named by the registry host), the private key of the GitHub App the executor reads
-- the code with (`github_app`, named by the App's slug) and the build rules (`build_rule`, named by a label of the
-- operator) become central secrets, authored and signed by the platform root and sealed to the device key of every
-- valid central executor like the secrets of step P3 (`agent_hub.central.secretformat`, 04-crypto.md section 4.15e).
-- The hub stores ciphertext and the metadata of the listing and opens none, so only the kind CHECK widens.
--
-- The change is additive: the previous hub code starts on this schema and never writes the new kinds.

ALTER TABLE hub.central_secret DROP CONSTRAINT central_secret_kind_check;
ALTER TABLE hub.central_secret ADD CONSTRAINT central_secret_kind_check
  CHECK (kind IN ('platform_model_key', 'platform_management_key', 'operator_subscription', 'registry_token',
                  'github_app', 'build_rule'));
