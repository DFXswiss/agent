-- 20261227063743_passkey_user_used: the active sign-in passkeys of a person, most recently used first (ADR-1191, #3190)
--
-- `GET /v1/me/approval-passkeys` (`agent_hub.auth.approval_passkeys.listing`) answers the active sign-in passkeys of a
-- person page by page, the most recently used first. `passkey_user` holds only the person, so each page read and sorted
-- every passkey of the person, also the removed ones, and nothing caps their number. This partial index holds the
-- active ones in the order of the list, so a page reads its own rows from the place where it begins. A sign-in moves
-- `last_used_at` and so writes one entry of this index.
--
-- `hub.passkey` holds one row per passkey of an account, so the index is built in the transaction of the migrations.

CREATE INDEX passkey_user_used ON hub.passkey (user_id, last_used_at DESC, credential_id) WHERE removed_at IS NULL;
