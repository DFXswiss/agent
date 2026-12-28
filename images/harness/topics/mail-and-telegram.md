<!-- when: before you read or send mail or Telegram messages with an account of a person -->
# Mail and Telegram

- A mailbox is one its owner released to this workgroup.
  A Telegram account is the task owner's own: an item of the agent vault that you never see, released for this
  workgroup, the task and the tool `telegram`.
- Never read a mailbox in a work VM and never ask for a mailbox password.
  When an answer says that the mailbox's owner signs in again, name that command in your answer and never try
  a sign-in yourself.
- A personal mailbox or account writes only in its owner's own tasks.
- Give every send an `idempotency_key`, so that a repetition never sends twice.
- When the owner asked to confirm every message, a send answers `pending` until the owner confirmed it, within
  15 minutes (`agent-platform vault held` and `vault decide`): name the wait in your answer and do not
  request it again.
- A failure that says the message may have been sent, or the draft stored, is never repeated blindly: read the chat or
  the mailbox first.
