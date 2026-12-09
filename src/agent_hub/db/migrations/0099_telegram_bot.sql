-- 0099_telegram_bot: the user's own Telegram bot for the hosted orchestrator (ADR-706; 02-data-model.md section 2.7).
--
-- The bot token is one credential record of the kind `telegram_bot` per user, sealed under the user's credential key
-- `CK` like every record: the hub stores ciphertext and never sees the token, a person's Telegram ID or a text. The
-- change notices of devices learn the new kind, the device requests the kind `telegram.link` (a code that links a
-- Telegram account to the bot, answered by the device of the owner's hosted orchestrator).
--
-- The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
-- orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
-- Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
-- executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
-- the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record
-- through; the chat texts it handles are session content under ADR-538 §4a / P7
-- (D-538-3).
--
-- `telegram_bot_use` is the plaintext the hub needs beside the record: the bot's numeric ID, which the owner's client
-- names when it writes the record, and the state of the bot as the serving device reports it (metadata: a state code,
-- when and by which device, two counters). Each row has its own ID; one user has one bot (`owner_id` unique among the
-- rows not removed, like the primary record) and a record one row (`credential_id` unique among the rows not removed);
-- one bot serves one user only once that user's token is confirmed: `claimed` is set when the serving device reports
-- `ok` (its `getMe` named the record's bot) and cleared when it reports `token_revoked` or `mismatch`, and `bot_id` is
-- unique among the claimed rows not removed only - a `bot_id` named without the bot's token never blocks its owner.
-- The hub never deletes a row and never overwrites a row's bot (E-66): when its record is deleted, names another bot
-- or a removed record's ID comes back, the row gets `removed_at` and loses its claim, and a new row takes its place
-- (`telegram.store.mirror`, `remove`); so the table has no foreign key to the record (whose row the credential route
-- still removes) and the writer holds no DELETE right on it. Every change is additive: the previous hub code starts on
-- this schema and never reads the table.

ALTER TABLE hub.credential_notice DROP CONSTRAINT credential_notice_kind_check;
ALTER TABLE hub.credential_notice ADD CONSTRAINT credential_notice_kind_check
  CHECK (kind IN ('github', 'anthropic_api_key', 'claude_subscription', 'mailbox', 'dfx_debug', 'personal_rules',
                  'kas', 'cloudflare_pages', 'telegram_bot'));

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link'));

CREATE TABLE hub.telegram_bot_use (
  id            uuid        PRIMARY KEY,
  credential_id uuid        NOT NULL,
  owner_id      uuid        NOT NULL,
  bot_id        bigint      NOT NULL CHECK (bot_id > 0),
  state         text        NOT NULL DEFAULT 'unchecked'
                CHECK (state IN ('unchecked', 'ok', 'token_revoked', 'conflict', 'unreachable', 'mismatch')),
  refused       integer     NOT NULL DEFAULT 0 CHECK (refused >= 0),
  blocked       integer     NOT NULL DEFAULT 0 CHECK (blocked >= 0),
  state_at      timestamptz NULL,
  device_id     uuid        NULL,
  claimed       boolean     NOT NULL DEFAULT false,
  removed_at    timestamptz NULL,
  CONSTRAINT telegram_bot_use_removed_unclaimed CHECK (removed_at IS NULL OR NOT claimed)
);
CREATE UNIQUE INDEX telegram_bot_use_credential_id_key ON hub.telegram_bot_use (credential_id) WHERE removed_at IS NULL;
CREATE UNIQUE INDEX telegram_bot_use_owner_id_key ON hub.telegram_bot_use (owner_id) WHERE removed_at IS NULL;
CREATE UNIQUE INDEX telegram_bot_use_bot_id_key ON hub.telegram_bot_use (bot_id) WHERE claimed AND removed_at IS NULL;

REVOKE ALL ON hub.telegram_bot_use FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.telegram_bot_use TO {writer};
