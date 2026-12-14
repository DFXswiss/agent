"""The link of a task's page in the web client: the one place that builds it (11-agent-access.md section 8.4).

Every result of the tool that names one task - `task create`, `task capture`, `task start`, `task show`, `task wait`,
`task follow`, `task prompt`, `task close`, `task edit`, `task replies`, every row of `task list`, `task overview`,
`task search` and `task children`, and the tasks of `pr responsible` - carries `url` beside the `task_id` it links
to: the absolute address `<origin>/o/<org_id>/t/<task_id>`. The web client is served by the hub itself
(`agent_hub.static_routes`), so the origin is the hub's address the account signs in with (`Account.origin`). An
agent gives its user this link when it reports a task, never the bare ID (`guide.md`, "Tasks"). The page leads a
browser that is signed out through the sign-in and back to the task (`web/src/ui/shell/guard.ts`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from agent_platform.account import Account

FIELD = "url"
"""The name of the field beside `task_id` (the one name of every result)."""
REPORT = "(tell your user the task by its `url`, the link of its page, never by the bare ID)"
"""The part of the next step of every command that creates or starts a task (`then` of the command tree)."""


def task_url(account: Account, org: object, task: object) -> str | None:
    """`<origin>/o/<org>/t/<task>`, the page of the task in the web client; None when the organization or the task is
    not known as text (a row that names neither gets no link that leads nowhere)."""
    if not isinstance(org, str) or not org or not isinstance(task, str) or not task:
        return None
    return f"{account.origin.rstrip('/')}/o/{quote(org, safe='')}/t/{quote(task, safe='')}"


def linked(account: Account, org: object, row: Mapping[str, Any]) -> dict[str, Any]:
    """`{url}` of the task the object `row` names by its `task_id` (spread it beside that `task_id`)."""
    return {FIELD: task_url(account, org, row.get("task_id"))}
