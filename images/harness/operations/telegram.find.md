<!-- when: to read the task owner's Telegram chats -->
- `telegram.find` – read the task owner's own Telegram chats: without `chat` the newest dialogs with their IDs, with it
  the newest messages of that chat.
  Read the topic `mail-and-telegram` first:
  `{"type": "telegram.find", "params": {"item": "0193002d-0000-7000-8000-0000000000c3", "chat": "@alice_example", "limit": 10}}`
