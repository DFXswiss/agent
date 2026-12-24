-- 20261224120548_org_kas: an organization may own one primary kas record, its KAS login (ADR-418 and ADR-1892 as amended)
-- requires: 20261224093007_org_program_subscriptions
--
-- The owner decision of 2026-12-23: the KAS login of the mail provider belongs to the organization, not to a person.
-- An organization holds at most one `kas` record, its primary record of the kind (the unique index
-- `credential_owner_primary` keeps it to one), sealed under the organization's credential key, which every active
-- admin reads (ADR-1892). A user's `kas` record from before stays as it is until its owner moves it to the
-- organization (`POST /v1/orgs/{org}/kas/move`: the same row, its owner changed in one statement). One widened check,
-- nothing else: the check of `20261224093007_org_program_subscriptions` with the organization's primary `kas` record
-- beside it; an older hub never writes such a record, and nothing it stored breaks the new check.

ALTER TABLE hub.credential DROP CONSTRAINT credential_org_check;
ALTER TABLE hub.credential ADD CONSTRAINT credential_org_check
  CHECK (
    owner_kind = 'user'
    OR (kind IN ('github', 'claude_subscription') AND NOT is_primary)
    OR kind = 'openai_subscription'
    OR (kind = 'kas' AND is_primary)
  );
