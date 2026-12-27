<!-- when: to read a released mailbox or to wait for a mail -->
- `mail.find` – read a released mailbox: the newest mails that match, or with `id` one mail with its text and links.
  With `wait_seconds` the platform waits for a new mail for you.
  Read the topic `mail-and-telegram` first:
  `{"type": "mail.find", "params": {"mailbox": "signup", "from": "noreply@example.com", "wait_seconds": 300, "body": true}}`
