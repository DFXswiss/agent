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
-- The subscription login of the second program is the device request `program.login`, routed like `claude.login`: a
-- kind of its own, so the hub sees in the signed header which login it routes (the plaintext is sealed to the device),
-- while `model.login` stays the held family's login, refused until the owner decides.
--
-- Every change is additive: the previous hub code starts on this schema and never writes the new kinds.

ALTER TABLE hub.credential_notice DROP CONSTRAINT credential_notice_kind_check;
ALTER TABLE hub.credential_notice ADD CONSTRAINT credential_notice_kind_check
  CHECK (kind IN ('github', 'anthropic_api_key', 'claude_subscription', 'mailbox', 'dfx_debug', 'personal_rules',
                  'kas', 'cloudflare_pages', 'telegram_bot', 'openai_api_key', 'openai_subscription'));

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link', 'model.check', 'model.login',
    'program.login'));
