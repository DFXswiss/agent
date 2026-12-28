<!-- when: to send a mail as the owner of a released mailbox -->
- `mail.send` – send a plain-text mail as the mailbox's owner.
  Read the topic `mail-and-telegram` first: whose mailbox may send, how the owner confirms it, and why every send
  carries an `idempotency_key`:
  `{"type": "mail.send", "params": {"mailbox": "office", "to": ["alice@example.com"], "subject": "Notes", "body": "Hello"}}`
