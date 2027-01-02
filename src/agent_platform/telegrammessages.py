"""`telegram messages`: what the linked Telegram accounts wrote, for the person's agent with full access (ADR-4749 D12,
ADR-5431 section 8; ADR-706).

A text of a linked Telegram account becomes a `prompt` event of the task of the person's hosted orchestrator, with
`"channel": "telegram"` in its sealed body (ADR-706 sections 1 and 4). The person reads these messages in the web chat
of that task. A locally connected agent got none of them: nothing named the task or told the Telegram prompts from the
others. This command is that reading for an agent:

1. `GET /v1/me/orchestration` says whether the caller is an agent with full access (`full_access`, ADR-5431 section 6).
   Any other agent - one whose certificate names the kind `session`, one the hub proves no kind of - is refused here
   with `hub_refused` `full_access_needed`, before anything is read. A revoked agent gets the hub's refusal of its
   signature on this first request, and the agent of another person reads only what is its own person's: the route
   names no user.
2. `GET /v1/me/orchestrator` names the task of the person's hosted orchestrator (`not_found` `no_orchestrator_task`
   without one).
3. The task's prompts are read from the newest, `PAGE` at a time and at most `PAGES` pages, each verified and opened
   with the caller's own key as every reader of a task does (`tasks.open_verified`); the ones whose body names the
   channel are the messages. A prompt the caller's key does not open is counted in `locked`, never shown as empty.

The answer: `{task_id, url, messages, next_before, complete, locked}` - `messages` oldest first, each `{id, seq, at,
author, text, attachments}` (`attachments`: the names of the files sent with it, `agent-platform task attachment` reads
one), `next_before` the position to pass to `--before` for older ones (None when the start of the chat was reached)
and `complete` false when the pages ran out before `--limit` messages were found.

The texts go to the command's answer and nowhere else. Nothing is stored and nothing is sent to Telegram: the agent
answers as its person does on the platform, with a prompt to the orchestrator (`agent-platform task prompt`), whose
answers the device mirrors to the linked chats (ADR-706 section 5).
"""

from __future__ import annotations

from typing import Any

from agent_platform import tasks
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.missionclaim import PATH as ORCHESTRATION_PATH
from agent_platform.orgs import find_org
from agent_platform.reader import newest_events
from agent_platform.sessions import task_row
from agent_platform.weblinks import task_url
from agent_runner.crypto.ids import is_uuid7

CHANNEL = "telegram"
LIMIT, LIMIT_MAX = 20, 100
PAGE = 50
"""The prompts read per request, newest first."""
PAGES = 20
"""The most pages one call reads: a chat with few Telegram texts among many prompts ends `complete` false."""


def require_full_access(account: Account) -> None:
    """Only an agent with full access of its person reads here (module docstring, 1)."""
    if account.call("GET", ORCHESTRATION_PATH).get("full_access") is not True:
        raise PlatformError("hub_refused", reason="full_access_needed")


def orchestrator_task(account: Account) -> str:
    """The task of the person's hosted orchestrator (`not_found` `no_orchestrator_task` without one)."""
    found = account.call("GET", "/v1/me/orchestrator").get("orchestrator")
    task = found.get("task_id") if isinstance(found, dict) else None
    if not isinstance(task, str) or not is_uuid7(task):
        raise PlatformError("not_found", reason="no_orchestrator_task")
    return task


def _message(event: dict[str, Any]) -> dict[str, Any] | None:
    """The message of a verified prompt of the channel, None for any other prompt."""
    body = event.get("body")
    if not isinstance(body, dict) or body.get("channel") != CHANNEL:
        return None
    refs = body.get("attachments")
    names = [ref.get("name") for ref in refs if isinstance(ref, dict)] if isinstance(refs, list) else []
    return {
        "id": event["id"],
        "seq": event["seq"],
        "at": event["ts"],
        "author": event["author"],
        "text": body.get("text"),
        "attachments": names,
    }


def telegram_messages(account: Account, limit: int = LIMIT, before: int | None = None) -> dict[str, Any]:
    """The newest `limit` messages of the channel below the position `before` (module docstring)."""
    if not 1 <= limit <= LIMIT_MAX or (before is not None and before < 1):
        raise PlatformError("invalid_argument")
    require_full_access(account)
    task = orchestrator_task(account)
    wg = str(task_row(account, task)["wg_id"])
    org = find_org(account, wg)
    found: list[dict[str, Any]] = []
    locked = 0
    cursor = before
    reached_start = left_out = False
    for _page in range(PAGES):
        tail = newest_events(account, wg, {"kinds": "prompt", "task": task}, PAGE, cursor)
        for item in reversed(tail.items):
            opened = tasks.open_verified(account, org, wg, item)
            if opened is None or opened["task"] != task:
                continue
            if opened.get("locked"):
                locked += 1
                continue
            message = _message(opened)
            if message is None:
                continue
            if len(found) < limit:
                found.append(message)
            else:
                left_out = True
        if tail.next_before is None:
            reached_start = True
            break
        cursor = tail.next_before
        if len(found) >= limit:
            break
    found.reverse()
    older = left_out or (len(found) >= limit and not reached_start)
    return {
        "task_id": task,
        "url": task_url(account, org, task),
        "messages": found,
        "next_before": found[0]["seq"] if older else (None if reached_start else cursor),
        "complete": reached_start or len(found) >= limit,
        "locked": locked,
    }


def _messages(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    return telegram_messages(account, args.limit, args.before)


def register(tree: Tree, group: Any) -> None:
    sub = tree.command(
        group,
        "messages",
        _messages,
        "what the linked Telegram accounts wrote to your user's hosted orchestrator, newest last (an agent with full "
        "access only)",
        example="agent-platform telegram messages --limit 20",
        words="telegram nachrichten lesen eingang verknüpft konto messages read inbound channel",
        then="agent-platform task prompt --task <task_id> --text -",
    )
    sub.add_argument("--limit", type=int, default=LIMIT, help=f"how many messages (1-{LIMIT_MAX}, default {LIMIT})")
    sub.add_argument("--before", type=int, help="only messages below this position (`next_before` of an answer)")
