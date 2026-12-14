-- 20261214065326_second_program_credentials: the credential kinds openai_api_key and openai_subscription as owner records sealed under CK, in the change notices (ADR-1027, ADR-538)
-- requires: 0099_telegram_bot
-- requires: 20261212104023_central_credential
--
-- The owner decision of 2026-12-14 (recorded in ADR-1027 and ADR-538): the second agent program runs exactly like the
-- first, and its credentials are handled exactly like the first program's. The API key and the subscription login of
-- its provider family (`openai_api_key`, `openai_subscription`) become records of `hub.credential`, sealed under the
-- owner's `CK` like `anthropic_api_key` and `claude_subscription`: the hub stores ciphertext, every device the owner's
-- `CK` reaches (the eligible devices and, through the platform key, every certified platform device) opens them, and
-- a change is noticed to those devices like a change of every other kind. `hub.credential` names no kind in a CHECK;
-- only the change notices do, so the two kinds are added there.
--
-- `hub.central_credential` stays as it is: its rows of these two kinds (written before this decision) are kept, listed
-- to their owner and removable, never deleted (E-66); the hub takes no new write of them there. The family `google`
-- keeps its records there.
--
-- Every change is additive: the previous hub code starts on this schema and never writes the new kinds.

ALTER TABLE hub.credential_notice DROP CONSTRAINT credential_notice_kind_check;
ALTER TABLE hub.credential_notice ADD CONSTRAINT credential_notice_kind_check
  CHECK (kind IN ('github', 'anthropic_api_key', 'claude_subscription', 'mailbox', 'dfx_debug', 'personal_rules',
                  'kas', 'cloudflare_pages', 'telegram_bot', 'openai_api_key', 'openai_subscription'));
