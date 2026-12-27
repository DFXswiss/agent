<!-- when: to store a draft in a released mailbox -->
- `mail.draft` – store a plain-text draft (`to`, `cc`, `bcc`, `subject`, `body`; no attachments) in the drafts folder
  of a mailbox released to this workgroup, for its owner to finish:
  `{"type": "mail.draft", "params": {"mailbox": "office", "to": ["alice@example.com"], "subject": "Notes", "body": "Hello"}}`
