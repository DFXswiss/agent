"""`telegram-prompt --session`: a text the user sent over Telegram, as a prompt of the hosted orchestrator's own task
(ADR-320; 05-runner.md section 17).

The runner of the device that runs the user's hosted orchestrator receives the text from the user's linked Telegram
account and hands it to the guest (`POST /v1/sessions/{id}/orchestrator/telegram`), which runs this command as the
account `agent-orch` with the input on stdin. It is the guest's own command (`relay.guest_command`), and the session's
agent cannot run it: not on a command line of the session, because the session users can neither read nor start the
tool in `/opt/agent-orch` nor enter its state directory (the OS account `agent-orch`, 05-runner.md section 17.4; only
the guest control process runs it as that account), and not through the MCP server's `run`, which refuses it
(`connector.REFUSED`). It is not in `relay.SESSION_ALLOWED`.

1. stdin `{session_id, task_id, text, prompt_id}`: the session the guest runs the orchestrator in, that session's task
   as the guest recorded it, the text (`tasks.PROMPT_MAX` characters, not blank) and the ID the prompt event takes (a
   UUIDv7 the runner derives from the bot and the Telegram update, `telegram.inbound.prompt_id`); anything else is
   `invalid_argument` before the hub is asked; a tool without the session's relay (no way to the hub) is
   `hub_unreachable`, which the guest answers `unavailable` (an unknown outcome for the runner, as for any failure
   whose outcome it cannot know).
2. `GET /v1/me/orchestrator` through the relay: unless the hub names exactly this task as the user's hosted
   orchestrator, this session as its newest main session and the orchestrator's phase as one whose main session runs
   (`telegrambot.LINK_PHASES`: running, connecting, paused), nothing is written: `orchestrator_starting` while its
   main session is on its way (`STARTING_PHASES`: starting, waiting - the runner keeps the text and hands it over
   again), else `not_orchestrator`. An answer of another shape is `hub_refused` (`response_invalid`, as
   `telegrambot.hub_state`), never `not_orchestrator`.
3. The text goes as an ordinary prompt of that task, sealed and signed by this agent (`tasks.send_prompt`) with
   `"channel": "telegram"` in its body and `prompt_id` as its event ID, through `POST /v1/tasks/{task}/prompts` (a
   write of `agent_hub.agents.scope.ORCHESTRATION_WRITES`) with `running_only`: a Telegram text never starts a main
   session and never reopens the task - the hub decides that under the task's locks, in the transaction of the write,
   so a main session that ended or a task closed after step 2 is `409 orchestrator_unavailable` (`not_running`) with
   nothing stored, which this command answers `not_orchestrator`. The answer is `{event_id, scope_seq, session_id}`;
   the text is never printed. A Telegram update handed over before (by this device after a lost answer, or by another
   device that served the bot) seals another event with the same ID, which the hub refuses as `409 event_conflict`:
   `prompt_taken`, nothing is sent twice. No upkeep runs around it (`upkeep.around`): its writes are no orchestration
   writes, and the check of step 2 comes before any write.
"""

from __future__ import annotations

import argparse
from typing import Any

from agent_platform import relay, tasks
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.session import checked_uuid, read_input
from agent_platform.telegrambot import LINK_PHASES
from agent_runner.telegram.forms import CHANNEL

COMMAND = "telegram-prompt"


STARTING_PHASES = ("starting", "waiting")
"""Phases of an orchestrator whose main session is on its way (a start or resume, or the platform continuing it after a
device failure): no prompt now, but the runner keeps the text (`orchestrator_starting`) instead of telling the chat that
the orchestrator does not run - the hub's view may lag the runner's."""


PHASES = ("closed", "ended", "stopping", "waiting", "starting", "paused", "connecting", "running")
"""Every phase `status.phase` of `GET /v1/me/orchestrator` may name (the enum of
`contracts/api/me-orchestrator-get.response.json`); another phase is an answer of another shape."""


def _invalid() -> PlatformError:
    return PlatformError("hub_refused", reason="response_invalid")


def named_phase(answer: object, session_id: str, task_id: str) -> str | None:
    """The phase of the orchestrator when `GET /v1/me/orchestrator` names `task_id` as the user's hosted orchestrator
    with `session_id` as its newest main session; None for a well-formed answer that names none, no session or another
    task or session; `hub_refused` (`response_invalid`) for an answer of another shape, as `telegrambot.hub_state` -
    never `not_orchestrator`, which would tell the chat that the orchestrator does not run."""
    if not isinstance(answer, dict) or "orchestrator" not in answer:
        raise _invalid()
    found = answer["orchestrator"]
    if found is None:
        return None
    if not isinstance(found, dict) or not isinstance(found.get("task_id"), str):
        raise _invalid()
    session, status = found.get("session"), found.get("status")
    if not isinstance(status, dict) or status.get("phase") not in PHASES:
        raise _invalid()
    if session is not None and not (isinstance(session, dict) and isinstance(session.get("session_id"), str)):
        raise _invalid()
    if session is None or found["task_id"] != task_id or session["session_id"] != session_id:
        return None
    return str(status["phase"])


def telegram_prompt(account: Account, given: dict[str, Any]) -> dict[str, Any]:
    """Steps 2 and 3 of the module docstring for the checked input `given`."""
    session_id, task_id = given["session_id"], given["task_id"]
    phase = named_phase(account.call("GET", "/v1/me/orchestrator"), session_id, task_id)
    if phase in STARTING_PHASES:
        raise PlatformError("orchestrator_starting")
    if phase not in LINK_PHASES:
        raise PlatformError("not_orchestrator")
    try:
        event_id, sent = tasks.send_prompt(
            account, task_id, given["text"], channel=CHANNEL, event_id=given["prompt_id"]
        )
    except PlatformError as error:
        if error.fields.get("hub_error") == "event_conflict":
            raise PlatformError("prompt_taken") from None
        if error.fields.get("hub_error") == "orchestrator_unavailable" and error.detail.get("reason") == "not_running":
            # the main session ended or the task closed between the check and the write: the hub stored nothing
            raise PlatformError("not_orchestrator") from None
        raise
    return {"event_id": event_id, "scope_seq": sent["scope_seq"], "session_id": sent["session_id"]}


def cmd_telegram_prompt(args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """Step 1, then the rest on the paired account (module docstring)."""
    if not args.session:
        raise PlatformError("invalid_argument")
    if relay.relay_path() is None:  # no way to the hub here: the guest answers `unavailable` (an unknown outcome)
        raise PlatformError("hub_unreachable")
    given = read_input(context.read_stdin(), {"session_id", "task_id", "text", "prompt_id"})
    checked_uuid(given["session_id"])
    checked_uuid(given["task_id"])
    checked_uuid(given["prompt_id"])
    if not isinstance(given["text"], str):
        raise PlatformError("invalid_argument")
    tasks.checked_prompt(given["text"])
    account = context.account(args)
    try:
        return telegram_prompt(account, given)
    finally:
        account.close()


def register(tree: Tree) -> None:
    sub = tree.add(
        tree.commands,
        COMMAND,
        cmd_telegram_prompt,
        "the guest's own command: a Telegram text of the user as a prompt of the hosted orchestrator's task",
        common=False,
        example="agent-platform telegram-prompt --session",
        words="telegram nachricht orchestrator gast guest message",
    )
    sub.add_argument("--session", action="store_true", help=argparse.SUPPRESS)
