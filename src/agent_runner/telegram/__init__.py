"""The runner's side of the hosted orchestrator's Telegram channel: the only code that talks to the Telegram Bot API
(`client`), long polling only, never a webhook; the hub never sees the bot token or a text."""
