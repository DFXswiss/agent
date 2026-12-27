<!-- when: to read a released mailbox or to wait for a mail -->
- `mail.find` – read a mailbox its owner released to this workgroup, named by its name or ID: the newest mails by
  sender, subject, time and folder (`inbox`, `spam`, `all`), or one mail (`id`) with its text and links; with
  `wait_seconds` (up to 300) the platform waits for a new mail for you.
  Never read a mailbox in a work VM and never
  ask for a mailbox password.
  A mailbox that signs in at its provider is read the same way; when the answer says that
  its owner signs in again, name that command in your answer and never try a sign-in yourself:
  `{"type": "mail.find", "params": {"mailbox": "signup", "from": "noreply@example.com", "wait_seconds": 300, "body": true}}`
