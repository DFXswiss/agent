<!-- when: to send a mail as the owner of a released mailbox -->
- `mail.send` – send a plain-text mail as the mailbox's owner (at most 50 addresses in `to`, `cc` and `bcc`; no
  attachments).
  A personal mailbox writes only in its owner's own tasks; a mailbox whose owner asked to confirm every
  message answers `pending` until the owner confirmed it (within 15 minutes; the owner sees and decides it with the
  held Telegram messages, `agent-platform vault held` and `vault decide`): name it in your answer and do not request it
  again.
  Give every send an `idempotency_key`, so a repetition never sends twice:
  `{"type": "mail.send", "params": {"mailbox": "office", "to": ["alice@example.com"], "subject": "Notes", "body": "Hello"}}`
