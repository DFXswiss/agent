-- 0047_personal_rules: the user's personal harness rules as a credential record of the kind `personal_rules`
-- (ADR-111; 02-data-model.md section 2.7, 04-crypto.md section 4.4).
--
-- The rules are one record per user in `hub.credential` like the Anthropic API key: sealed under the user's credential
-- key `CK`, so the hub stores ciphertext and sees only owner, kind, version and epoch. Only the change notices of
-- devices name the kinds in a constraint; it learns the new kind. Nothing else changes for existing rows.

ALTER TABLE hub.credential_notice DROP CONSTRAINT credential_notice_kind_check;
ALTER TABLE hub.credential_notice ADD CONSTRAINT credential_notice_kind_check
  CHECK (kind IN ('github', 'anthropic_api_key', 'claude_subscription', 'mailbox', 'dfx_debug', 'personal_rules'));
