-- 20270102014348_telegram_inbox: the sealed messages of the linked Telegram account for an agent with full access, and the request kind telegram.message (ADR-5556)
-- requires: 20270101185200_browser_operate
-- requires: 20261210092540_row_history
--
-- `telegram_inbox` holds one row per incoming message of a person's linked Telegram account and per agent with full
-- access of that person (`agent_hub.telegram.inbox`): the device that serves the person's Telegram channel seals the
-- message to the key of the agent and signs it, and the hub stores that envelope, which it cannot open. `seq` is the
-- order the hub stored the rows in, which the agent pages by; `id` is the event ID the device derives from the bot and
-- the update, so a message handed over twice is stored once per agent.
--
-- A row is removed seven days after it was stored (the job `telegram.inbox_expire`) and with the revocation of its
-- agent, in that transaction. What a removed row was stays in `hub.row_history` without its envelope: who it was for,
-- which device took it and when.
--
-- The device request kind `telegram.message` asks the serving device to send one text through the person's bot.
--
-- Additive: the previous hub code neither reads nor writes the table and stores no request of the new kind, and the new
-- constraint admits every row it writes.

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link', 'model.check', 'model.login',
    'program.login', 'github.release_review', 'github.person_act', 'browser.operate',
    'telegram.message'));

CREATE TABLE hub.telegram_inbox (
  seq        bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  agent_id   uuid        NOT NULL,
  id         uuid        NOT NULL,
  user_id    uuid        NOT NULL,
  device_id  uuid        NOT NULL,
  envelope   text        NOT NULL CHECK (octet_length(envelope) BETWEEN 2 AND 131072),
  created_at timestamptz NOT NULL,
  UNIQUE (agent_id, id)
);
-- what an agent reads: its rows after the last one it read, in the order they were stored
CREATE INDEX telegram_inbox_agent ON hub.telegram_inbox (agent_id, seq);
-- what the job removes: the rows older than seven days
CREATE INDEX telegram_inbox_created ON hub.telegram_inbox (created_at);

CREATE TRIGGER telegram_inbox_history AFTER DELETE ON hub.telegram_inbox
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'seq', 'envelope', '', '');

REVOKE ALL ON hub.telegram_inbox FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.telegram_inbox TO {writer};
