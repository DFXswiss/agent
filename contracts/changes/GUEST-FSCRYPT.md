# GUEST-FSCRYPT – contract changes

Additive.
The guest encrypts each session folder with fscrypt under a key the runner derives from the task key, so
the task wipe of ADR-776, which destroys the task key, leaves only ciphertext of the folder (ADR-776 section 4).

## Guest API
- `guest/sessions-create.request.json`: new optional `fs_key`, the session folder's key - 64 bytes as 86 base64url
  characters without padding (`^[A-Za-z0-9_-]{86}$`).
  The guest adds it to the file system's keyring and sets an
  fscrypt v2 policy on the new, empty session directory before anything is written there; on a resume it adds the key
  again.
  A refusal of the kernel is `sandbox_failed`.
  The runner sends it with every start and resume, only to a guest
  of this change (`agent_runner.subagents.guest_features.FSCRYPT`); an older guest gets no key and keeps the folder as
  before.
- `POST /v1/contexts/{id}/stage`: new optional header `X-Folder-Key` (the same key): the staging directory is encrypted
  with it; a malformed key is `400 request_invalid`, a refusal of the kernel `503 unavailable`.
- `POST /v1/sessions/{id}/context/export`: the same optional header `X-Folder-Key`: the guest adds the key before it
  reads, so the checkpoint of a session that ended with a restart of the VM (its folder locked until then) is taken; a
  malformed key is `400 request_invalid`, a refusal of the kernel `503 unavailable` with `detail.cause` `folder_key`.
  The file export serves only a live session (`409` otherwise), whose start or resume brought the key.
- `guest/session-control.request.json` (`purge`, ADR-776): `503 unavailable` has the new `detail.cause` `key_left`
  while the kernel keeps the folder key of the session's directory or staging (files still in use); the runner asks
  again as for `journal_unacked` and `user_left`.
- `GET /v1/journal` (`guest/journal/record.json`): the `body` of a record of a kind with content (all but
  `session.state`, `guest.error`, `usage`, `session.tools_ready`, `session.pr_missing`, `ping.delivered`, `metrics`) of
  a session that got `fs_key` may be the new `body_sealed` `{"sealed": "v1.<base64url>"}`: the guest keeps the
  session's journal content sealed under a key
  derived from the folder key (`agent_guest.journalseal`; HKDF-SHA256, a keyed SHAKE256 stream with HMAC-SHA256),
  and only the runner opens it (`agent_runner.sessions.sealed`).
  `seq`, `ts`, `session_id` and `kind` stay as they
  are.
  Records of a session without a key and VM-level records are unchanged.
- Guest change file: `src/agent_guest/contract_changes/GUEST-FSCRYPT.json`.
- Fixtures: `guest/sessions-create.request/valid/folder-key.json`,
  `guest/sessions-create.request/invalid/folder-key-short.json`, `guest/journal.response/valid/sealed.json`.
