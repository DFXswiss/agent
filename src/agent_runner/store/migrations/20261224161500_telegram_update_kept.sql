-- 20261224161500_telegram_update_kept: a Telegram message the orchestrator cannot take is kept (ADR-706 section 4)
-- requires: 0077_telegram
--
-- `kept_at`: when the bridge first kept the update beyond its first holds (its offset stays unconfirmed, so Telegram
-- keeps the message itself). `told`: the fixed words of the texts the chat already got for this message
-- (`agent_runner.telegram.inbound.OUTCOMES`), so none goes twice. Times and fixed words only, never a text.
ALTER TABLE runner.telegram_update ADD COLUMN kept_at timestamptz;
ALTER TABLE runner.telegram_update ADD COLUMN told text[] NOT NULL DEFAULT '{}';
