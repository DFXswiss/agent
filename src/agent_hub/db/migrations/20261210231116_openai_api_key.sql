-- 20261210231116_openai_api_key: OpenAI API keys use the existing credential record and device notices.
-- requires: 0099_telegram_bot

ALTER TABLE hub.credential_notice DROP CONSTRAINT credential_notice_kind_check;
ALTER TABLE hub.credential_notice ADD CONSTRAINT credential_notice_kind_check
  CHECK (kind IN ('github', 'anthropic_api_key', 'openai_api_key', 'claude_subscription', 'mailbox', 'dfx_debug',
                  'personal_rules', 'kas', 'cloudflare_pages', 'telegram_bot'));
