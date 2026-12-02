-- 0062_loki_credential: the login of a person at the log store (Loki) as a credential record of the kind `loki`
-- (the operation `loki.query`, ADR-440; 02-data-model.md section 2.7, 04-crypto.md section 4.4).
--
-- The login is one record per user in `hub.credential` like the DFX debug sign-in: sealed under the user's credential
-- key `CK`, so the hub stores ciphertext and sees only owner, kind, version and epoch. Only the change notices of
-- devices name the kinds in a constraint; it learns the new kind. Nothing else changes for existing rows.

ALTER TABLE hub.credential_notice DROP CONSTRAINT credential_notice_kind_check;
ALTER TABLE hub.credential_notice ADD CONSTRAINT credential_notice_kind_check
  CHECK (kind IN ('github', 'anthropic_api_key', 'claude_subscription', 'mailbox', 'dfx_debug', 'personal_rules',
                  'kas', 'loki'));
