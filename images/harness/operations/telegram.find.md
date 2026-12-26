<!-- when: to read the task owner's Telegram chats -->
- `telegram.find` – read the task owner's own Telegram chats with the owner's account, an item of the agent vault
  (kind `telegram_account`) that you never see: without `chat` the newest dialogs with their IDs; with `chat` (`me`,
  `@username` or an ID of that list) its newest messages, older than `before_id`, containing `query`; `limit` at most
  50.
  Only for an item whose policy names this task's workgroup, the task and the tool `telegram`:
  `{"type": "telegram.find", "params": {"item": "0193002d-0000-7000-8000-0000000000c3", "chat": "@alice_example", "limit": 10}}`
