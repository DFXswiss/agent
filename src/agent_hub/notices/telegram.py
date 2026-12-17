"""The Telegram messages of monitors as the hub hands them (ADR-1495 section 2; `agent_hub.monitorops.messages`,
channel `telegram`).

- `listed`: an owner's open messages, oldest first, to the device of the newest main session of the owner's hosted
  orchestrator whatever its state (the bridge on that device keeps serving the chat after the session ended),
  `session_id` that session, `text` the hub's plain German text, `covers` the message alone. The device sends the text
  to every linked chat of the owner's bot itself; no model turn takes part.
- `outcome`: `delivered` (sent to at least one linked chat) and `refused` with its code (`no_linked_chat`,
  `token_revoked`, `no_bot`, `send_failed`) are stored once and end the listing; `held` (the bot's pause, a device that
  does not serve the channel now) leaves it listed. A message of another device or session is `404 not_found`.

A runner before ADR-1495 does not know the kind and leaves the notice out (`agent_runner.notices.delivery.notice_of`
answers None for it), so the message waits for the updated runner and is never lost.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.monitorops import messages

KIND = "telegram"


def listed(connection: Any, device: UUID, limit: int) -> list[dict[str, Any]]:
    """At most `limit` messages the device is to send now (module docstring)."""
    return [{**item, "kind": KIND} for item in messages.telegram_listed(connection, device, max(limit, 0))]


outcome = messages.telegram_outcome
"""The device's outcome of one message (module docstring)."""
