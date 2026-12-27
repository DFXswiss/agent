<!-- when: to send a Telegram message as the task owner -->
- `telegram.send` – send one plain-text message of at most 4096 characters as the task owner.
  Read the topic `mail-and-telegram` first: whose account may send, how the owner confirms it, and why every send
  carries an `idempotency_key`:
  `{"type": "telegram.send", "params": {"item": "0193002d-0000-7000-8000-0000000000c3", "chat": "@alice_example", "text": "Hello"}}`
