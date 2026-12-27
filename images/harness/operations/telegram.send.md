<!-- when: to send a Telegram message as the task owner -->
- `telegram.send` – send one plain-text message (at most 4096 characters, no formatting, optionally `reply_to` a
  message ID) to a chat as the account's owner.
  A personal account writes only in its owner's own tasks; an account
  whose owner asked to confirm every message answers `pending` until the owner confirmed it (within 15 minutes): say
  so in your answer and do not request it again.
  Give every send an `idempotency_key`, so a repetition never sends twice; a
  failure that says the message may have been sent is never repeated blindly - read the chat first:
  `{"type": "telegram.send", "params": {"item": "0193002d-0000-7000-8000-0000000000c3", "chat": "@alice_example", "text": "Hello"}}`
