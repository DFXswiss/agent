<!-- when: to flag or move a mail of a released mailbox -->
- `mail.label` – set or clear flags of one mail of a `mail.find` answer (`add`, `remove`: `seen`, `flagged`,
  `answered` or a keyword) and/or move it (`move`: `inbox`, `spam`, `archive`, `trash`):
  `{"type": "mail.label", "params": {"mailbox": "office", "id": "inbox:12", "add": ["seen"], "move": "archive"}}`
