"""`mission claim`, `lead`, `watch` and `passes`: several orchestrators of one user, one mission.

A user may run several orchestrators at once: local sessions of this tool and the hosted orchestrator. They share the
hub's claim on the passes (one holder, with an expiry), its leads per task and per pull request, and its list of watched
tasks (`agent_hub.orchestration`), so none does the work of another or acts against it.

- **Who calls.** Sessions of one computer share one agent, so each declares a name of its own: `--as <name>` on any
  command, or `AGENT_PLATFORM_LEAD` for all of a session (`declare`). The hub then refuses that session's writes on a
  task or a pull request another orchestrator leads (`hub_refused`, reason `led_by_other`, with `holder` and `until`).
  The hosted orchestrator needs no name: the hub knows it as `hosted`. Without a name nothing is refused, and a claim or
  a lead cannot be taken (`lead_name_missing`).
- **Handing over.** `--to <name>` names a session of this computer's agent, with `--to-agent <agent_id>` one of another
  computer (`agents list`), and `--to hosted` the hosted orchestrator.
- **The passes.** The platform starts the passes of the hosted orchestrator by itself; `mission passes` shows their
  state, the last and the next one and why they stand still, and pauses or resumes them.
- **`--force`** ends, sets or hands over a lead another orchestrator holds: only on the user's word; the hub audits it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from agent_platform import pulls, relay
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_runner.crypto.encoding import format_time

PATH = "/v1/me/orchestration"
LEAD_ENV = "AGENT_PLATFORM_LEAD"
HOSTED = "hosted"
NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
LEAD_HOURS = 24
"""How long a lead holds when neither `--until` nor `--hours` names its end."""
WORDS = "mission orchestrator durchgang pass"
"""They follow the words of a command's own group: a search answers five commands, fewer than carry these."""


def declare(account: Account, args: Any, context: Context) -> None:
    """Send the name of `--as`, else of `AGENT_PLATFORM_LEAD`, with every request of this command; nothing in a session,
    where the hub knows the hosted orchestrator itself."""
    name = getattr(args, "as_name", None) or context.environ.get(LEAD_ENV, "")
    if not name or relay.relay_path() is not None:
        return
    if NAME_RE.fullmatch(name) is None or name == HOSTED:
        raise PlatformError("invalid_argument", reason="lead_name_invalid")
    account.client.lead_as(name)


def lead_of_pull(account: Account, repo: str, number: int) -> dict[str, Any] | None:
    """The lead of another orchestrator that decides for this pull request, for a step whose request does not name the
    pull request to the hub (`pr ready`, whose order is sealed); None for a caller no lead holds back: one without a
    name, an agent with full access as the hub's answer names it (`full_access`, ADR-5431), and in a session every
    agent but the hosted orchestrator, which alone the hub lets read the leads there."""
    if relay.relay_path() is None and account.client.lead is None:
        return None
    try:
        answer = account.call("GET", f"{PATH}?{urlencode({'repo': repo, 'number': number})}")
    except PlatformError as error:
        # `not_found`: a hub from before the leads; `mode_needs_instruction`: the agent of an ordinary session
        if error.fields.get("hub_error") in ("not_found", "mode_needs_instruction"):
            return None
        raise
    leads = answer.get("leads")
    if not isinstance(leads, list) or not all(isinstance(lead, dict) for lead in leads):
        raise unverified("response_invalid")
    if answer.get("full_access") is True:
        return None  # no lead holds back a write of an agent with full access at the hub (ADR-5431), so none here
    return next((lead for lead in leads if lead.get("own") is not True and answer.get("caller") is not None), None)


def _to(account: Account, args: Any) -> dict[str, Any]:
    if args.to == HOSTED:
        if args.to_agent is not None:
            raise PlatformError("invalid_argument")
        return {"name": HOSTED}
    if NAME_RE.fullmatch(args.to) is None or (args.to_agent is None and relay.relay_path() is not None):
        raise PlatformError("invalid_argument")
    return {"agent_id": uuid_argument(args.to_agent or account.agent_id), "name": args.to}


def _target(args: Any) -> dict[str, Any]:
    if args.task is not None:
        return {"task_id": uuid_argument(args.task)}
    repo, number = pulls.parse_ref(args.pr)
    return {"repo": repo, "number": number}


def _until(args: Any, default: int | None = None) -> dict[str, str]:
    if args.until is not None:
        return {"until": args.until}
    hours = args.hours if args.hours is not None else default
    if hours is None:
        return {}
    if hours < 1:
        raise PlatformError("invalid_argument")
    return {"until": format_time(datetime.now(UTC) + timedelta(hours=hours))}


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    answer = account.call("GET", PATH)
    return {"caller": answer.get("caller"), "claim": answer.get("claim")}


def _claim(action: str) -> Any:
    def work(account: Account, args: Any, context: Context) -> dict[str, Any]:
        body: dict[str, Any] = {"action": action}
        if getattr(args, "minutes", None) is not None:
            body["seconds"] = args.minutes * 60
        if action == "handover":
            body["to"] = _to(account, args)
        return account.call("POST", f"{PATH}/claim", body)

    return work


def _set(account: Account, args: Any, context: Context) -> dict[str, Any]:
    body = {"action": "set", "target": _target(args), "force": args.force, **_until(args, LEAD_HOURS)}
    return account.call("POST", f"{PATH}/leads", body)


def _handover(account: Account, args: Any, context: Context) -> dict[str, Any]:
    body = {"action": "handover", "target": _target(args), "to": _to(account, args), "force": args.force}
    return account.call("POST", f"{PATH}/leads", {**body, **_until(args)})


def _end(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return account.call("POST", f"{PATH}/leads", {"action": "end", "target": _target(args), "force": args.force})


def _leads(account: Account, args: Any, context: Context) -> dict[str, Any]:
    path = PATH
    if args.pr is not None:
        repo, number = pulls.parse_ref(args.pr)
        path = f"{PATH}?{urlencode({'repo': repo, 'number': number})}"
    answer = account.call("GET", path)
    return {"caller": answer.get("caller"), "leads": answer.get("leads"), "cut": answer.get("leads_cut")}


def _watch(action: str) -> Any:
    def work(account: Account, args: Any, context: Context) -> dict[str, Any]:
        return account.call("POST", f"{PATH}/watched", {"action": action, "task_id": uuid_argument(args.task)})

    return work


def _watched(account: Account, args: Any, context: Context) -> dict[str, Any]:
    answer = account.call("GET", PATH)
    return {"watched": answer.get("watched"), "cut": answer.get("watched_cut")}


def _passes(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return account.call("GET", f"{PATH}/passes")


def _steer(action: str) -> Any:
    def work(account: Account, args: Any, context: Context) -> dict[str, Any]:
        return account.call("POST", f"{PATH}/passes", {"action": action})

    return work


def _to_options(sub: Any) -> None:
    sub.add_argument("--to", required=True, metavar="NAME", help="the orchestrator that takes over, or `hosted`")
    sub.add_argument("--to-agent", metavar="AGENT_ID", help="its agent on another computer (default: this agent)")


def _target_options(sub: Any) -> None:
    which = sub.add_mutually_exclusive_group(required=True)
    which.add_argument("--task", help="the task")
    which.add_argument("--pr", metavar="OWNER/NAME#N", help="the pull request")


def _end_options(sub: Any) -> None:
    when = sub.add_mutually_exclusive_group()
    when.add_argument("--until", help="the end (YYYY-MM-DDTHH:MM:SS.mmmZ), at most 14 days ahead")
    when.add_argument("--hours", type=int, help="the end in hours from now")


def _force_option(sub: Any) -> None:
    sub.add_argument("--force", action="store_true", help="also against another orchestrator: only on the user's word")


def _register_claim(tree: Tree, mission: Any) -> None:
    group = tree.group("claim", "Who runs the passes of the user's orchestrators.", parent=mission)
    words = f"claim anspruch belegen freigeben übergeben {WORDS}"
    for name, text, after in (
        ("take", "Take the passes while nobody holds them, or renew the own claim.", "renew --as orchestrator"),
        ("renew", "Renew the own claim before it expires.", ""),
        ("handover", "Give the own claim to another orchestrator.", "show"),
        ("release", "End the own claim, so another orchestrator can take it at once.", ""),
    ):
        to = " --to hosted" if name == "handover" else ""
        example = f"agent-platform mission claim {name} --as orchestrator{to}"
        then = f"agent-platform mission claim {after}" if after else ""
        sub = tree.command(group, name, _claim(name), text, example=example, words=words, then=then)
        if name != "release":
            sub.add_argument("--minutes", type=int, help="how long it holds without a renewal (5 to 120, default 45)")
        if name == "handover":
            _to_options(sub)
    text = "Who holds the claim on the passes, since when and until when."
    tree.command(group, "show", _show, text, example="agent-platform mission claim show", words=words)


def _register_lead(tree: Tree, mission: Any) -> None:
    group = tree.group("lead", "Which orchestrator leads a task or a pull request.", parent=mission)
    words = f"lead leitung zuweisung führt pull request pr aufgabe task {WORDS}"
    sub = tree.command(
        group,
        "set",
        _set,
        "Lead a task (with its pull requests) or one pull request until a time (default 24 hours).",
        example="agent-platform mission lead set --as release-lead --task <task_id> [--hours 24]",
        words=words,
        then="agent-platform mission lead end --as release-lead --task <task_id>",
    )
    _target_options(sub)
    _end_options(sub)
    _force_option(sub)
    sub = tree.command(
        group,
        "handover",
        _handover,
        "Give the own lead to another orchestrator; its end stays unless a new one is named.",
        example="agent-platform mission lead handover --as release-lead --task <task_id> --to orchestrator",
        words=words,
    )
    _target_options(sub)
    _to_options(sub)
    _end_options(sub)
    _force_option(sub)
    sub = tree.command(
        group,
        "end",
        _end,
        "End the own lead before its time.",
        example="agent-platform mission lead end --as release-lead --pr <owner>/<name>#<n>",
        words=words,
    )
    _target_options(sub)
    _force_option(sub)
    sub = tree.command(
        group,
        "list",
        _leads,
        "The live leads: who leads what, since when and until when.",
        example="agent-platform mission lead list",
        words=words,
        trim="first",
    )
    sub.add_argument("--pr", metavar="OWNER/NAME#N", help="only the lead that decides for this pull request")


def _register_watch(tree: Tree, mission: Any) -> None:
    group = tree.group("watch", "The tasks the passes watch.", parent=mission)
    words = f"watch beobachten aufgabe task {WORDS}"
    listed = "agent-platform mission watch list"
    for name, text in (("add", "Watch a task in the passes."), ("remove", "Watch a task no more.")):
        example = f"agent-platform mission watch {name} --task <task_id>"
        sub = tree.command(group, name, _watch(name), text, example=example, words=words, then=listed)
        sub.add_argument("--task", required=True, help="the task")
    text = "The tasks the passes watch, the newest first."
    tree.command(group, "list", _watched, text, example=listed, words=words, trim="first")


def _register_passes(tree: Tree, mission: Any) -> None:
    group = tree.group("passes", "The passes the platform starts for the hosted orchestrator.", parent=mission)
    words = f"passes durchgänge hosted wake zeitplan pause pausieren fortsetzen {WORDS}"
    text = "The state of the passes, why they stand still, the last and the next one."
    shown = "agent-platform mission passes show"
    tree.command(group, "show", _passes, text, example=shown, words=words)
    for name, line in (
        ("pause", "Start no more passes until they are resumed; a pass that runs goes on."),
        ("resume", "Start the passes again by their schedule."),
    ):
        example = f"agent-platform mission passes {name}"
        tree.command(group, name, _steer(name), line, example=example, words=words, then=shown)


def register(tree: Tree) -> None:
    mission = tree.group("mission", "The mission of the user's orchestrators.")
    _register_claim(tree, mission)
    _register_lead(tree, mission)
    _register_watch(tree, mission)
    _register_passes(tree, mission)
