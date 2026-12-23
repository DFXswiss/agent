-- 20261221215857_org_program_subscription: an organization may own one primary openai_subscription record (ADR-1882 amendment)
-- requires: 20261221110000_subscription_transfer
--
-- ADR-1882 as amended on 2026-12-21: the subscription login of the second agent program is held by the organization
-- like its Claude subscriptions (ADR-1892), sealed under the organization's credential key. An organization holds at
-- most one such record, its primary record of the kind (the unique index `credential_owner_primary` keeps it to one);
-- every session of the organization pinned to the program's family runs on it before its owner's own record
-- (`agent_hub.models.access.org_program_step`). One widened check, nothing else: an older hub never writes such a
-- record, and nothing it stored breaks the new check.

ALTER TABLE hub.credential DROP CONSTRAINT credential_org_check;
ALTER TABLE hub.credential ADD CONSTRAINT credential_org_check
  CHECK (
    owner_kind = 'user'
    OR (kind IN ('github', 'claude_subscription') AND NOT is_primary)
    OR (kind = 'openai_subscription' AND is_primary)
  );
