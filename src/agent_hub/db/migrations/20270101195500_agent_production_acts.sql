-- 20270101195500_agent_production_acts: what an agent with full access registers or approves for production names it
-- requires: 20261219165955_deploy_mailbox
-- requires: 20261219170459_release_approvals
-- requires: 20261224102037_release_review
-- requires: 20261224114757_release_canary
-- requires: 20261230080000_release_gesture
-- requires: 20261231210000_agent_proof
--
-- An agent with full access registers an approval key and a deploy device, signs a deploy and approves a release with a
-- proof of its own key (ADR-5312). Each of these rows names the agent and its generation, and it counts only while
-- that agent is active: every reader asks for the agent's row in its own statement (`agent_hub.agents.production`), so
-- the revocation of the agent ends all of it by the one update of `hub.agent`.
--
-- - `hub.agent.approval_key_at`, `approval_key_proof`, `approval_key_retired_at`: the agent's own signing key is its
--   approval key from `approval_key_at` on, registered on the proof `approval_key_proof`, until it is retired.
-- - `hub.deploy_target.made_by_agent`, `made_by_gen`: the agent that registered the target; `taken_over_by` and
--   `taken_over_at`: the member who took it over, from when on it is bound to no agent.
-- - `hub.deploy_entry.by_agent`, `by_gen`: the agent that stored a signature entry.
-- - `hub.release_approval` and `hub.release_approval_again`: `agent_id`, `agent_gen` and `proof_id` of an approval an
--   agent gave on its own proof (`hub.agent_proof`).
-- - `hub.release_canary.agent_id`: the agent that created the canary task of a release, which counts while that agent
--   is not revoked (`agent_hub.release.canary`).
--
-- Additive: every column is nullable and empty in the existing rows, which stay as they are. The previous hub code
-- starts on this schema and never names the columns. The tables are locked before, together with those of the other
-- migrations of the release (20270101060005_agent_acts_lock_order).

ALTER TABLE hub.agent
  ADD COLUMN approval_key_at timestamptz,
  ADD COLUMN approval_key_proof uuid,
  ADD COLUMN approval_key_retired_at timestamptz,
  ADD CONSTRAINT agent_approval_key_check CHECK (
    (approval_key_at IS NULL) = (approval_key_proof IS NULL)
    AND (approval_key_retired_at IS NULL OR approval_key_at IS NOT NULL)
  );

ALTER TABLE hub.deploy_target
  ADD COLUMN made_by_agent uuid,
  ADD COLUMN made_by_gen integer,
  ADD COLUMN taken_over_by uuid,
  ADD COLUMN taken_over_at timestamptz,
  ADD CONSTRAINT deploy_target_taken_over_check CHECK (
    (taken_over_at IS NULL) = (taken_over_by IS NULL)
    AND (taken_over_at IS NULL OR made_by_agent IS NOT NULL)
  );
-- the targets an agent registered, for the count of what its revocation ends
CREATE INDEX deploy_target_made_by_agent ON hub.deploy_target (made_by_agent)
  WHERE made_by_agent IS NOT NULL AND taken_over_at IS NULL;

ALTER TABLE hub.deploy_entry
  ADD COLUMN by_agent uuid,
  ADD COLUMN by_gen integer,
  ADD CONSTRAINT deploy_entry_by_agent_check CHECK (by_agent IS NULL OR kind = 'signature');
CREATE INDEX deploy_entry_by_agent ON hub.deploy_entry (by_agent) WHERE by_agent IS NOT NULL;

ALTER TABLE hub.release_approval
  ADD COLUMN agent_id uuid,
  ADD COLUMN agent_gen integer,
  ADD COLUMN proof_id uuid,
  ADD CONSTRAINT release_approval_agent_check CHECK ((agent_id IS NULL) = (proof_id IS NULL));
CREATE INDEX release_approval_agent ON hub.release_approval (agent_id) WHERE agent_id IS NOT NULL;

ALTER TABLE hub.release_approval_again
  ADD COLUMN agent_id uuid,
  ADD COLUMN agent_gen integer,
  ADD COLUMN proof_id uuid,
  ADD CONSTRAINT release_approval_again_agent_check CHECK ((agent_id IS NULL) = (proof_id IS NULL));

ALTER TABLE hub.release_canary ADD COLUMN agent_id uuid;
